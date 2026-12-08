-- Seleção de influenciadoras, 07/12/2026 (campanha/influenciadoras.py).
--
-- Pedido do Pedro: cada influenciadora recebe um link só dela, com N peças para
-- escolher dentre uma lista definida para ela. A página (annis.store/pages/selecao,
-- tema/influenciadoras/page.selecao.liquid) mostra as peças sem preço, ela escolhe
-- até N com tamanho, preenche nome, contato, CPF e endereço, e envia. Não há
-- pagamento nem pedido na Shopify (Pedro, 07/12): o campanha/influenciadoras.py dá
-- baixa no estoque, faz a etiqueta no contrato dos Correios e avisa no Telegram; a
-- régua lê o convite como pedido "#INF<id>", na versão "presente".
--
-- A página grava pela chave publicável, só pelas funções do esquema site.
-- Dados pessoais ficam só no banco, nunca no repositório.

create table if not exists campanha.influ_convites (
  id            bigserial primary key,
  token         text not null unique,
  nome          text not null,                 -- como a Annis chama a influenciadora (interno)
  n             int  not null check (n between 1 and 20),
  pecas         jsonb not null,                -- [{handle, titulo, guia}] na ordem da vitrine
  frete         text not null default 'PAC',   -- PAC (padrão, Pedro 07/12) ou Sedex, título igual ao do checkout
  criado_em     timestamptz not null default now(),
  cancelado_em  timestamptz,
  enviado_em    timestamptz,
  escolha       jsonb,                         -- [{handle, variante_id, titulo, tamanho}]
  dados         jsonb,                         -- nome, email, telefone, cpf, cep, rua, numero, complemento, bairro, cidade, uf
  processando   timestamptz,
  processado_em timestamptz,
  pedido        text,
  erro          text
);
-- Coleção oculta da influenciadora (template collection.selecao), 07/12: a página
-- é a mesma da sale, só sem preço (Pedro).
alter table campanha.influ_convites add column if not exists colecao text;
-- Convite de teste (prévia do Pedro), 07/12: o envio mostra a tela final sem
-- validar nem gravar nada, então nunca vira pedido e o link pode ser testado de novo.
alter table campanha.influ_convites add column if not exists teste boolean not null default false;
-- Dias úteis de produção da seleção (peça sob encomenda), gravado ao processar,
-- para o status dos pedidos (avisos.status_pedidos) contar o prazo de postagem.
alter table campanha.influ_convites add column if not exists dias_producao int;
alter table campanha.influ_convites alter column frete set default 'PAC';

-- O que a página precisa para abrir: nome, N e peças. Link cancelado devolve só
-- o estado; link já usado devolve também a escolha, para ela ver sem mudar.
create or replace function site.influ_convite(token text) returns jsonb
language sql stable security definer set search_path = '' as $$
  select case
    when c.id is null then jsonb_build_object('ok', false, 'erro', 'link')
    when c.cancelado_em is not null then jsonb_build_object('ok', false, 'erro', 'cancelado')
    -- Já enviada (07/12, Pedro): ela pode voltar e ver o que escolheu, sem mudar nada.
    when c.enviado_em is not null then jsonb_build_object('ok', true, 'enviada', true, 'nome', split_part(c.nome, ' ', 1), 'n', c.n,
                                                          'pecas', c.pecas, 'colecao', c.colecao, 'escolha', c.escolha)
    else jsonb_build_object('ok', true, 'nome', split_part(c.nome, ' ', 1), 'n', c.n, 'pecas', c.pecas, 'colecao', c.colecao)
  end
  from (select 1) x
  left join campanha.influ_convites c on c.token = influ_convite.token;
$$;

-- Envio da escolha. Confere o link, o número de peças, se cada peça está na lista
-- dela e os dados de entrega; a disponibilidade do tamanho o processador confere
-- de novo na Shopify antes de dar baixa.
create or replace function site.influ_enviar(token text, escolha jsonb, dados jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  c campanha.influ_convites;
  d jsonb := '{}';
  cpf text; tel text; cep text; e text; k int; soma int; dv int;
  permitidos text[];
  campo text;
begin
  select * into c from campanha.influ_convites x where x.token = influ_enviar.token for update;
  if c.id is null then return jsonb_build_object('ok', false, 'erro', 'link'); end if;
  if c.cancelado_em is not null then return jsonb_build_object('ok', false, 'erro', 'cancelado'); end if;
  if c.enviado_em is not null then return jsonb_build_object('ok', false, 'erro', 'enviado'); end if;

  if jsonb_typeof(influ_enviar.escolha) <> 'array' or jsonb_array_length(influ_enviar.escolha) < 1
     or jsonb_array_length(influ_enviar.escolha) > c.n then
    return jsonb_build_object('ok', false, 'erro', 'quantidade');
  end if;
  select array_agg(p ->> 'handle') into permitidos from jsonb_array_elements(c.pecas) p;
  if exists (select 1 from jsonb_array_elements(influ_enviar.escolha) i
             where not (i ->> 'handle' = any (permitidos)) or coalesce(i ->> 'variante_id', '') !~ '^[0-9]+$') then
    return jsonb_build_object('ok', false, 'erro', 'peca');
  end if;
  if c.teste then
    return jsonb_build_object('ok', true, 'nome', split_part(c.nome, ' ', 1), 'teste', true);
  end if;

  foreach campo in array array['nome', 'email', 'telefone', 'cpf', 'cep', 'rua', 'numero', 'complemento', 'bairro', 'cidade', 'uf'] loop
    d := d || jsonb_build_object(campo, left(btrim(regexp_replace(coalesce(influ_enviar.dados ->> campo, ''), '\s+', ' ', 'g')), 120));
  end loop;
  if length(d ->> 'nome') < 5 or position(' ' in d ->> 'nome') = 0 then
    return jsonb_build_object('ok', false, 'erro', 'nome');
  end if;
  e := lower(d ->> 'email');
  if e !~ '^[^@[:space:]]+@[^@[:space:]]+\.[a-z]{2,}$' then return jsonb_build_object('ok', false, 'erro', 'email'); end if;
  tel := regexp_replace(d ->> 'telefone', '\D', '', 'g');
  if length(tel) in (12, 13) and left(tel, 2) = '55' then tel := substr(tel, 3); end if;
  if tel !~ '^[1-9][1-9](9[0-9]{8}|[2-5][0-9]{7})$' then return jsonb_build_object('ok', false, 'erro', 'telefone'); end if;
  -- CPF com dígito verificador (a nota fiscal precisa dele válido).
  cpf := regexp_replace(d ->> 'cpf', '\D', '', 'g');
  if cpf !~ '^[0-9]{11}$' or cpf ~ '^(.)\1{10}$' then return jsonb_build_object('ok', false, 'erro', 'cpf'); end if;
  for dv in 10..11 loop
    soma := 0;
    for k in 1..dv - 1 loop soma := soma + substr(cpf, k, 1)::int * (dv + 1 - k); end loop;
    if ((soma * 10) % 11) % 10 <> substr(cpf, dv, 1)::int then return jsonb_build_object('ok', false, 'erro', 'cpf'); end if;
  end loop;
  cep := regexp_replace(d ->> 'cep', '\D', '', 'g');
  if cep !~ '^[0-9]{8}$' then return jsonb_build_object('ok', false, 'erro', 'cep'); end if;
  if length(d ->> 'rua') < 3 or length(d ->> 'numero') < 1 or length(d ->> 'bairro') < 2
     or length(d ->> 'cidade') < 2 or upper(d ->> 'uf') !~ '^[A-Z]{2}$' then
    return jsonb_build_object('ok', false, 'erro', 'endereco');
  end if;
  d := d || jsonb_build_object('email', e, 'telefone', tel, 'cpf', cpf, 'cep', cep, 'uf', upper(d ->> 'uf'));

  update campanha.influ_convites x
     set enviado_em = now(), dados = d,
         escolha = (select jsonb_agg(jsonb_build_object('handle', i ->> 'handle', 'variante_id', i ->> 'variante_id',
                                                        'titulo', left(i ->> 'titulo', 120), 'tamanho', left(i ->> 'tamanho', 20)))
                    from jsonb_array_elements(influ_enviar.escolha) i)
   where x.id = c.id;
  return jsonb_build_object('ok', true, 'nome', split_part(c.nome, ' ', 1));
end $$;

revoke all on function site.influ_convite(text), site.influ_enviar(text, jsonb, jsonb) from public;
grant execute on function site.influ_convite(text), site.influ_enviar(text, jsonb, jsonb) to anon;

-- Agendamento: o processador (workflow influenciadoras.yml) dá baixa, faz a etiqueta e avisa.
-- Só dispara o workflow quando há seleção esperando, para não rodar o Actions à toa.
select cron.schedule('annis-influenciadoras', '*/5 * * * *', $$
  select avisos.disparar_workflow('influenciadoras.yml', null)
   where exists (select 1 from campanha.influ_convites
                  where enviado_em is not null and processado_em is null and erro is null and cancelado_em is null and not teste)
$$);
