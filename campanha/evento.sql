-- Cadastro do estande no Mercado do Bem, 12 e 13/12/2026 (campanha/evento.py).
--
-- A página annis.store/pages/evento roda no iPad do estande e grava aqui pela
-- chave publicável, só pelas funções do esquema site. Dois tipos (Pedro, 04/12):
--   visita  quem passou no estande: 10% de cashback na primeira compra no site
--   compra  quem comprou no estande (a equipe digita a senha): cupom de 10%
-- A senha fica em campanha.evento_config, fora do repositório e fora da página.
-- Nada de dado de cliente no repositório: só no banco.

create table if not exists campanha.evento_cadastros (
  id            bigserial primary key,
  evento        text not null default 'mercado-do-bem-2026-12',
  tipo          text not null check (tipo in ('visita', 'compra')),
  nome          text not null,
  email         text not null,
  telefone      text not null,
  criado_em     timestamptz not null default now(),
  processando   timestamptz,
  processado_em timestamptz,
  cliente_id    text,
  codigo        text,
  desconto_id   text,
  erro          text,
  unique (evento, tipo, email)
);

create table if not exists campanha.evento_config (
  chave text primary key,
  valor text not null
);

-- A equipe digita a senha no iPad, ou a cliente que comprou lê o QR code de
-- compra (chave_qr no link, Pedro 04/12): a página confere antes do modo compra.
create or replace function site.evento_senha(senha text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from campanha.evento_config c
                 where c.chave in ('senha_compra', 'chave_qr') and c.valor = senha);
$$;

create or replace function site.evento_cadastrar(nome text, email text, telefone text, senha text default null)
returns jsonb
language plpgsql security definer set search_path = '' as $$
#variable_conflict use_column
declare
  n  text := btrim(regexp_replace(coalesce(nome, ''), '\s+', ' ', 'g'));
  e  text := lower(btrim(coalesce(email, '')));
  t  text := regexp_replace(coalesce(telefone, ''), '\D', '', 'g');
  tp text := 'visita';
  teto int;
  novo int;
  cod text;
  base text;
  k int;
  palavras text[];
begin
  if length(t) in (12, 13) and left(t, 2) = '55' then t := substr(t, 3); end if;
  if length(n) < 2 or n !~ '[[:alpha:]]' then
    return jsonb_build_object('ok', false, 'erro', 'nome');
  end if;
  if e !~ '^[^@[:space:]]+@[^@[:space:]]+\.[a-z]{2,}$' then
    return jsonb_build_object('ok', false, 'erro', 'email');
  end if;
  if t !~ '^[1-9][1-9](9[0-9]{8}|[2-5][0-9]{7})$' then
    return jsonb_build_object('ok', false, 'erro', 'telefone');
  end if;
  if coalesce(senha, '') <> '' then
    if not site.evento_senha(senha) then
      return jsonb_build_object('ok', false, 'erro', 'senha');
    end if;
    tp := 'compra';
  end if;
  -- Trava contra uso da página fora do estande: no máximo 150 cupons e 2.000 cadastros.
  teto := case when tp = 'compra' then 150 else 2000 end;
  if (select count(*) from campanha.evento_cadastros c where c.tipo = tp) >= teto then
    return jsonb_build_object('ok', false, 'erro', 'limite');
  end if;
  -- Quem comprou já sai da tela com o cupom (Pedro, 04/12: o e-mail cai no lixo do Hotmail).
  -- Código 001PEDRO.C: contador, primeiro nome e inicial do sobrenome, sem acento.
  -- O cupom fica ativo na Shopify na volta seguinte do campanha/evento.py (até 2 min).
  if tp = 'compra' then
    select c.codigo into cod from campanha.evento_cadastros c
     where c.tipo = 'compra' and c.email = e and c.evento = 'mercado-do-bem-2026-12';
    if cod is not null then
      return jsonb_build_object('ok', true, 'tipo', tp, 'novo', false, 'nome', split_part(n, ' ', 1), 'codigo', cod);
    end if;
    palavras := regexp_split_to_array(upper(translate(n, 'ÁÀÂÃÄáàâãäÉÈÊËéèêëÍÌÎÏíìîïÓÒÔÕÖóòôõöÚÙÛÜúùûüÇçÑñ',
                                                        'AAAAAaaaaaEEEEeeeeIIIIiiiiOOOOOoooooUUUUuuuuCcNn')), ' ');
    base := left(regexp_replace(palavras[1], '[^A-Z]', '', 'g'), 12);
    if array_length(palavras, 1) > 1 then
      -- Ponto entre o nome e a inicial (Pedro, 04/12): 001JULIA.S
      base := base || '.' || left(regexp_replace(palavras[array_length(palavras, 1)], '[^A-Z]', '', 'g'), 1);
    end if;
    if base = '' then base := 'ANNIS'; end if;
    k := (select count(*) from campanha.evento_cadastros c where c.codigo is not null) + 1;
    loop
      cod := lpad(k::text, 3, '0') || base;
      exit when not exists (select 1 from campanha.evento_cadastros c where c.codigo = cod)
            and not exists (select 1 from campanha.cashback b where b.codigo = cod);
      k := k + 1;
    end loop;
  end if;
  insert into campanha.evento_cadastros (tipo, nome, email, telefone, codigo)
  values (tp, left(n, 80), left(e, 120), t, cod)
  on conflict (evento, tipo, email) do nothing;
  get diagnostics novo = row_count;
  return jsonb_build_object('ok', true, 'tipo', tp, 'novo', novo = 1, 'nome', split_part(n, ' ', 1), 'codigo', cod);
end $$;

create unique index if not exists evento_cadastros_codigo on campanha.evento_cadastros (codigo) where codigo is not null;
revoke all on function site.evento_senha(text), site.evento_cadastrar(text, text, text, text) from public;
grant execute on function site.evento_senha(text), site.evento_cadastrar(text, text, text, text) to anon;

-- O cashback do visitante entra na mesma tabela do Novembro Annis, marcado pela origem.
alter table campanha.cashback add column if not exists origem text not null default 'novembro';

-- QR code de quem comprou na tela do iPad (Pedro, 04/12): o endereço da imagem
-- (que carrega a chave do cupom) só sai depois da senha da equipe.
create or replace function site.evento_qr_compra(senha text) returns text
language sql stable security definer set search_path = '' as $$
  select c.valor from campanha.evento_config c
  where c.chave = 'qr_compra_url'
    and exists (select 1 from campanha.evento_config s where s.chave = 'senha_compra' and s.valor = senha);
$$;
revoke all on function site.evento_qr_compra(text) from public;
grant execute on function site.evento_qr_compra(text) to anon;

-- Agendamento (pg_cron chama o workflow evento.yml): a cada 2 min de 04/12 (testes do Pedro) a 14/12 e a cada 15 min até o fim do mês.
-- select cron.schedule('annis-evento', '*/2 * 4-14 12 *', $$select avisos.disparar_workflow('evento.yml', null)$$);
-- select cron.schedule('annis-evento-depois', '*/15 * 15-31 12 *', $$select avisos.disparar_workflow('evento.yml', null)$$);

-- Convite por e-mail (campanha/convite_evento.py, workflow convite.yml), Pedro 06/12:
-- select cron.schedule('annis-convite-c1', '0 22 6 12 *', $$select avisos.disparar_workflow('convite.yml', '{"qual": "c1"}')$$);
-- select cron.schedule('annis-convite-c2', '0 22 11 12 *', $$select avisos.disparar_workflow('convite.yml', '{"qual": "c2"}')$$);
