-- Avisos da loja no Telegram (grupo ANNIS), 04/10/2026.
--
-- Roda dentro do Supabase, sem depender do GitHub (o agendador de lá já
-- atrasou de 3 a 4 horas) nem de computador ligado:
--   - a cada 2 minutos, pedido novo, Pix vencido sem pagamento e carrinho
--     abandonado novo viram mensagem;
--   - todo dia às 23h de Brasília, fechamento com hoje, semana e mês;
--   - na mesma volta de 2 minutos, enquanto houver pedido esperando nota
--     fiscal, consulta a Olist e manda a DANFE em PDF no grupo (avisos.notas
--     e o workflow danfe.yml).
--
-- As credenciais (Shopify, Telegram, Olist, GitHub) ficam no cofre do Supabase (vault),
-- com nomes annis_*, gravadas por avisos/configurar.py a partir do .env.
-- Nada de segredo neste arquivo, que é público no GitHub.
--
-- O esquema "avisos" não é exposto pela API do Supabase.

create extension if not exists http with schema extensions;
create extension if not exists pg_cron with schema pg_catalog;
grant usage on schema cron to postgres;

create schema if not exists avisos;

create table if not exists avisos.enviados (
  id     text primary key,
  tipo   text not null,
  criado timestamptz not null default now()
);

create table if not exists avisos.estado (
  chave  text primary key,
  valor  text,
  expira timestamptz,
  em     timestamptz not null default now()
);

-- Cada tentativa de mandar uma nota para a SEFAZ e o que a Olist respondeu.
-- Criada em 16/11/2026, quando a NF 184 não foi transmitida na primeira
-- tentativa e não havia como saber o motivo.
create table if not exists avisos.nf_tentativas (
  id_nota   text not null,
  numero    text,
  pedido    text,
  tentativa int  not null,
  em        timestamptz not null default now(),
  resposta  text,
  primary key (id_nota, tentativa)
);

create or replace function avisos.segredo(nome text) returns text
language sql stable security definer set search_path = '' as $$
  select decrypted_secret from vault.decrypted_secrets where name = 'annis_' || nome
$$;

-- R$ 1.234,56
create or replace function avisos.brl(v numeric) returns text
language sql immutable as $$
  select 'R$ ' || translate(to_char(coalesce(v, 0), 'FM999,999,990.00'), ',.', '.,')
$$;

create or replace function avisos.shopify_token() returns text
language plpgsql security definer set search_path = extensions, public as $$
declare
  t text; e timestamptz; r http_response; j jsonb;
begin
  select valor, expira into t, e from avisos.estado where chave = 'shopify_token';
  if t is not null and e > now() + interval '10 minutes' then
    return t;
  end if;
  perform http_set_curlopt('CURLOPT_CONNECTTIMEOUT_MS', '10000');
  perform http_set_curlopt('CURLOPT_TIMEOUT_MS', '20000');
  r := http_post(
    'https://' || avisos.segredo('shopify_loja') || '.myshopify.com/admin/oauth/access_token',
    'grant_type=client_credentials'
      || '&client_id=' || urlencode(avisos.segredo('shopify_client_id'))
      || '&client_secret=' || urlencode(avisos.segredo('shopify_client_secret')),
    'application/x-www-form-urlencoded');
  if r.status <> 200 then
    raise exception 'token da Shopify: HTTP %', r.status;
  end if;
  j := r.content::jsonb;
  t := j ->> 'access_token';
  insert into avisos.estado (chave, valor, expira, em)
  values ('shopify_token', t, now() + make_interval(secs => coalesce((j ->> 'expires_in')::int, 86399)), now())
  on conflict (chave) do update set valor = excluded.valor, expira = excluded.expira, em = now();
  return t;
end $$;

create or replace function avisos.shopify(consulta text, variaveis jsonb default '{}') returns jsonb
language plpgsql security definer set search_path = extensions, public as $$
declare r http_response; j jsonb;
begin
  perform http_set_curlopt('CURLOPT_CONNECTTIMEOUT_MS', '10000');
  perform http_set_curlopt('CURLOPT_TIMEOUT_MS', '20000');
  r := http((
    'POST',
    'https://' || avisos.segredo('shopify_loja') || '.myshopify.com/admin/api/2026-07/graphql.json',
    array[http_header('X-Shopify-Access-Token', avisos.shopify_token())],
    'application/json',
    jsonb_build_object('query', consulta, 'variables', variaveis)::text
  )::http_request);
  if r.status <> 200 then
    raise exception 'Shopify: HTTP %', r.status;
  end if;
  j := r.content::jsonb;
  if j ? 'errors' then
    raise exception 'Shopify: %', left(j ->> 'errors', 300);
  end if;
  return j -> 'data';
end $$;

-- Três tentativas, com 10 s para conectar. O `http` do Postgres deixa só 1 s
-- de conexão por padrão (o CURLOPT_TIMEOUT_MS vale para a resposta, não para
-- conectar), e em 10/10/2026 o fechamento das 23h morreu num pico de
-- lentidão do Telegram: "Failed to connect ... after 1002 ms".
create or replace function avisos.telegram(texto text) returns void
language plpgsql security definer set search_path = extensions, public as $$
declare r http_response; tentativa int := 0; erro text;
begin
  loop
    tentativa := tentativa + 1;
    begin
      perform http_set_curlopt('CURLOPT_CONNECTTIMEOUT_MS', '10000');
      perform http_set_curlopt('CURLOPT_TIMEOUT_MS', '20000');
      r := http_post(
        'https://api.telegram.org/bot' || avisos.segredo('telegram_token') || '/sendMessage',
        jsonb_build_object('chat_id', avisos.segredo('telegram_chat'), 'text', texto,
                           'disable_web_page_preview', true)::text,
        'application/json');
      if r.status = 200 then
        return;
      end if;
      erro := 'HTTP ' || r.status || ' ' || left(r.content, 200);
    exception when others then
      erro := sqlerrm;
    end;
    exit when tentativa >= 3;
    perform pg_sleep(5);
  end loop;
  raise exception 'Telegram, depois de 3 tentativas: %', erro;
end $$;

-- Itens: "- Colete de Jacquard Trama - Vinho · M" (quantidade quando passa de 1)
create or replace function avisos.itens(linhas jsonb) returns text
language sql immutable as $$
  select coalesce(string_agg(
    '- ' || (l ->> 'title')
      || case when coalesce(l ->> 'variantTitle', '') not in ('', 'Default Title')
              then ' · ' || (l ->> 'variantTitle') else '' end
      || case when (l ->> 'quantity')::int > 1 then ' · ' || (l ->> 'quantity') || ' un' else '' end,
    E'\n'), '')
  from jsonb_array_elements(coalesce(linhas, '[]')) l
$$;

create or replace function avisos.lugar(endereco jsonb) returns text
language sql immutable as $$
  select nullif(concat_ws('/', nullif(endereco ->> 'city', ''), nullif(endereco ->> 'provinceCode', '')), '')
$$;

create or replace function avisos.anota_erro(msg text) returns void
language sql security definer as $$
  insert into avisos.estado (chave, valor, em) values ('ultimo_erro', left(msg, 500), now())
  on conflict (chave) do update set valor = excluded.valor, em = now()
$$;

-- Pedido com a caixinha "Quero embalagem para presente" marcada no carrinho
-- (atributo "Para presente: Sim", tema/presente/, 11/12/2026).
create or replace function avisos.presente(pedido jsonb) returns boolean
language sql immutable as $$
  select exists (select 1 from jsonb_array_elements(coalesce(pedido -> 'customAttributes', '[]')) a
                 where a ->> 'key' = 'Para presente' and a ->> 'value' = 'Sim')
$$;

-- Cada aviso é enviado e anotado num bloco próprio: se o Telegram falhar no
-- meio, o que já foi enviado fica anotado e não se repete na próxima volta.
create or replace function avisos.checar() returns void
language plpgsql security definer set search_path = extensions, public as $$
declare
  desde text := to_char((now() - interval '2 days') at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"');
  semear boolean := not exists (select 1 from avisos.estado where chave = 'semeado');
  d jsonb; n jsonb; texto text; nome text; lugar text; contato text; compras int;
begin
  -- Pedidos novos
  d := avisos.shopify($q$
    query($q: String!) {
      orders(first: 30, sortKey: CREATED_AT, reverse: true, query: $q) {
        nodes {
          id name test tags
          displayFinancialStatus
          totalPriceSet { shopMoney { amount } }
          discountCodes
          customer { displayName numberOfOrders phone }
          shippingAddress { city provinceCode phone }
          billingAddress { phone }
          lineItems(first: 20) { nodes { title variantTitle quantity } }
          customAttributes { key value }
        }
      }
    }$q$, jsonb_build_object('q', 'created_at:>=' || desde));
  for n in select * from jsonb_array_elements(d -> 'orders' -> 'nodes') loop
    continue when exists (select 1 from avisos.enviados where id = n ->> 'id');
    if not semear then
      nome := coalesce(nullif(n -> 'customer' ->> 'displayName', ''), 'Cliente sem nome');
      lugar := avisos.lugar(n -> 'shippingAddress');
      compras := (n -> 'customer' ->> 'numberOfOrders')::int;
      -- Seleção de influenciadora (campanha/influenciadoras.py, 07/12/2026): pedido
      -- de R$ 0, nota de remessa em doação feita à mão (Pedro), etiqueta também.
      if (n -> 'tags') ? 'influenciadora' then
        texto := 'Seleção de influenciadora ' || (n ->> 'name')
          || E'\n' || nome || coalesce(' · ' || lugar, '')
          || E'\n' || avisos.itens(n -> 'lineItems' -> 'nodes')
          || E'\nNota de remessa em doação e etiqueta: à mão, fora do PDF do dia.';
      else
      texto := 'Novo pedido ' || (n ->> 'name') || ' · ' || avisos.brl((n -> 'totalPriceSet' -> 'shopMoney' ->> 'amount')::numeric)
        || case when (n ->> 'test')::boolean then ' (teste)' else '' end
        || E'\n' || nome || coalesce(' · ' || lugar, '')
        || case when compras > 1 then ' · ' || compras || 'ª compra' else ' · primeira compra' end
        || E'\n' || avisos.itens(n -> 'lineItems' -> 'nodes')
        || E'\n' || case n ->> 'displayFinancialStatus'
                      when 'PAID' then 'Pago'
                      when 'PENDING' then 'Aguardando pagamento'
                      when 'AUTHORIZED' then 'Pagamento autorizado'
                      else coalesce(n ->> 'displayFinancialStatus', '') end
        || case when jsonb_array_length(coalesce(n -> 'discountCodes', '[]')) > 0
                then ' · Cupom: ' || (select string_agg(x, ', ') from jsonb_array_elements_text(n -> 'discountCodes') x)
                else '' end
        -- Caixinha "Quero embalagem para presente" do carrinho (tema/presente/, 11/12/2026).
        || case when avisos.presente(n) then E'\nPARA PRESENTE: mandar a sacolinha' else '' end;
      end if;
    end if;
    begin
      if not semear then perform avisos.telegram(texto); end if;
      insert into avisos.enviados (id, tipo) values (n ->> 'id', 'pedido') on conflict do nothing;
      -- Pedido novo passa a esperar a nota fiscal (ver avisos.notas). Seleção de
      -- influenciadora não: a nota é de remessa em doação, feita à mão.
      if not semear and n ->> 'displayFinancialStatus' <> 'EXPIRED'
         and not coalesce((n -> 'tags') ? 'influenciadora', false) then
        insert into avisos.enviados (id, tipo) values ('aguarda_nf:' || ltrim(n ->> 'name', '#'), 'aguarda nota')
        on conflict do nothing;
      end if;
    exception when others then
      perform avisos.anota_erro(sqlerrm);
      return;
    end;
  end loop;

  -- Pix que venceu sem pagamento (a Shopify marca o pedido como EXPIRED).
  -- Venda quase fechada: a cliente escolheu, preencheu e só não pagou.
  for n in select * from jsonb_array_elements(d -> 'orders' -> 'nodes')
           where value ->> 'displayFinancialStatus' = 'EXPIRED' loop
    continue when exists (select 1 from avisos.enviados where id = 'pix:' || (n ->> 'id'));
    if not semear then
      nome := coalesce(nullif(n -> 'customer' ->> 'displayName', ''), 'Cliente sem nome');
      contato := case
        when coalesce(n -> 'customer' ->> 'phone', n -> 'shippingAddress' ->> 'phone', n -> 'billingAddress' ->> 'phone') is not null
          then 'tem telefone' else 'sem telefone' end;
      texto := 'Pix do pedido ' || (n ->> 'name') || ' venceu sem pagar · '
        || avisos.brl((n -> 'totalPriceSet' -> 'shopMoney' ->> 'amount')::numeric)
        || E'\n' || nome || ' · ' || contato
        || E'\n' || avisos.itens(n -> 'lineItems' -> 'nodes');
    end if;
    begin
      if not semear then perform avisos.telegram(texto); end if;
      insert into avisos.enviados (id, tipo) values ('pix:' || (n ->> 'id'), 'pix vencido') on conflict do nothing;
      delete from avisos.enviados where id = 'aguarda_nf:' || ltrim(n ->> 'name', '#');
    exception when others then
      perform avisos.anota_erro(sqlerrm);
      return;
    end;
  end loop;

  -- Carrinhos abandonados novos
  d := avisos.shopify($q$
    query($q: String!) {
      abandonedCheckouts(first: 30, sortKey: CREATED_AT, reverse: true, query: $q) {
        nodes {
          id
          totalPriceSet { shopMoney { amount } }
          customer { displayName email phone numberOfOrders }
          shippingAddress { city provinceCode phone }
          billingAddress { phone }
          lineItems(first: 20) { nodes { title variantTitle quantity } }
        }
      }
    }$q$, jsonb_build_object('q', 'created_at:>=' || desde));
  for n in select * from jsonb_array_elements(d -> 'abandonedCheckouts' -> 'nodes') loop
    continue when exists (select 1 from avisos.enviados where id = n ->> 'id');
    if not semear then
      nome := coalesce(nullif(n -> 'customer' ->> 'displayName', ''), 'Sem nome');
      lugar := avisos.lugar(n -> 'shippingAddress');
      contato := case
        when coalesce(n -> 'customer' ->> 'phone', n -> 'shippingAddress' ->> 'phone', n -> 'billingAddress' ->> 'phone') is not null
          then 'tem telefone'
        when n -> 'customer' ->> 'email' is not null then 'só email'
        else 'sem contato' end;
      texto := 'Carrinho abandonado · ' || avisos.brl((n -> 'totalPriceSet' -> 'shopMoney' ->> 'amount')::numeric)
        || E'\n' || nome || coalesce(' · ' || lugar, '') || ' · ' || contato
        || E'\n' || avisos.itens(n -> 'lineItems' -> 'nodes')
        || E'\nNa fila da aba Recuperar do portal.';
    end if;
    begin
      if not semear then perform avisos.telegram(texto); end if;
      insert into avisos.enviados (id, tipo) values (n ->> 'id', 'carrinho') on conflict do nothing;
    exception when others then
      perform avisos.anota_erro(sqlerrm);
      return;
    end;
  end loop;

  if semear then
    insert into avisos.estado (chave, valor) values ('semeado', now()::text) on conflict do nothing;
  end if;
  delete from avisos.estado where chave = 'ultimo_erro';

  -- Notas fiscais dos pedidos que estão esperando nota. Num bloco próprio:
  -- problema na Olist não pode atrasar os avisos de pedido.
  begin
    perform avisos.notas();
  exception when others then
    perform avisos.anota_erro('notas: ' || sqlerrm);
  end;
exception when others then
  perform avisos.anota_erro(sqlerrm);
end $$;

-- Olist ERP, API 2.0. Parâmetros já no formato do corpo do POST (a=1&b=2).
create or replace function avisos.olist(metodo text, parametros text) returns jsonb
language plpgsql security definer set search_path = extensions, public as $$
declare r http_response; j jsonb;
begin
  perform http_set_curlopt('CURLOPT_TIMEOUT_MS', '20000');
  r := http_post(
    'https://api.tiny.com.br/api2/' || metodo || '.php',
    'token=' || urlencode(avisos.segredo('olist_token')) || '&formato=json&' || parametros,
    'application/x-www-form-urlencoded');
  if r.status <> 200 then
    raise exception 'Olist %: HTTP %', metodo, r.status;
  end if;
  j := r.content::jsonb -> 'retorno';
  -- Pesquisa sem resultado volta como erro na API 2.0 ("A consulta não retornou registros").
  if j ->> 'status' <> 'OK' and coalesce(j ->> 'codigo_erro', '') <> '20' then
    raise exception 'Olist %: %', metodo, left(j ->> 'erros', 300);
  end if;
  return j;
end $$;

-- Dispara um workflow do repositório (danfe.yml, envios.yml), com entradas opcionais.
drop function if exists avisos.disparar_workflow(text);
create or replace function avisos.disparar_workflow(arquivo text, entradas jsonb default null) returns void
language plpgsql security definer set search_path = extensions, public as $$
declare r http_response;
begin
  perform http_set_curlopt('CURLOPT_TIMEOUT_MS', '15000');
  r := http((
    'POST',
    'https://api.github.com/repos/pedroacirino-crypto/annis-financeiro/actions/workflows/' || arquivo || '/dispatches',
    array[http_header('Authorization', 'Bearer ' || avisos.segredo('github_token')),
          http_header('Accept', 'application/vnd.github+json'),
          http_header('User-Agent', 'annis-avisos')],
    'application/json',
    jsonb_build_object('ref', 'main', 'inputs', coalesce(entradas, '{}'::jsonb))::text
  )::http_request);
  if r.status <> 204 then
    raise exception 'GitHub %: HTTP % %', arquivo, r.status, left(r.content, 200);
  end if;
end $$;

-- Baixa na Shopify do que os Correios já receberam (postado), três vezes ao dia.
create or replace function avisos.disparar_baixa() returns void
language plpgsql security definer as $$
begin
  perform avisos.disparar_workflow('envios.yml', '{"modo": "baixa"}');
exception when others then
  perform avisos.anota_erro('baixa: ' || sqlerrm);
end $$;

-- Nota em PDF e etiqueta de cada pedido, na pasta do Drive.
create or replace function avisos.disparar_danfe() returns void
language sql security definer as $$ select avisos.disparar_workflow('danfe.yml', null) $$;

-- PDF do dia (etiquetas e notas), 12h05 de segunda a sexta; feriado o script pula.
create or replace function avisos.disparar_envios() returns void
language plpgsql security definer as $$
begin
  perform avisos.disparar_workflow('envios.yml', null);
exception when others then
  perform avisos.anota_erro('envios: ' || sqlerrm);
  perform avisos.telegram('O PDF dos envios de hoje não foi disparado: ' || left(sqlerrm, 200));
end $$;

-- Nota fiscal dos pedidos novos, 07/10/2026. A Olist puxa o pedido da Shopify
-- e gera a nota sozinha, alguns minutos depois do pedido. Enquanto houver
-- pedido esperando nota ("aguarda_nf:<número>", anotado por avisos.checar),
-- esta função pergunta à Olist; sem pedido esperando, não consulta nada.
--   - nota pendente: manda para a SEFAZ pela API, até 3 vezes com 4 minutos
--     entre elas, guardando cada resposta em avisos.nf_tentativas; se
--     continuar pendente depois da terceira, avisa uma vez com a última
--     resposta da Olist;
--   - nota autorizada: dispara o workflow que manda o PDF no grupo (ele tira a
--     marca do pedido depois de enviar);
--   - nota rejeitada pela SEFAZ: avisa uma vez;
--   - pedido há 3 dias sem nota: avisa e para de esperar.
create or replace function avisos.notas() returns void
language plpgsql security definer set search_path = extensions, public as $$
declare
  fuso constant text := 'America/Sao_Paulo';
  ret jsonb; n jsonb; pedido text; idn text; precisa_pdf boolean := false; ultimo timestamptz;
  tentativas int; ultima timestamptz; resp text;
begin
  if not exists (select 1 from avisos.enviados where id like 'aguarda_nf:%') then
    return;
  end if;

  for pedido in delete from avisos.enviados
                where id like 'aguarda_nf:%' and criado < now() - interval '3 days'
                returning substr(id, 12) loop
    perform avisos.telegram('Pedido #' || pedido || ' está há 3 dias sem nota fiscal autorizada na Olist.');
  end loop;

  ret := avisos.olist('notas.fiscais.pesquisa',
    'tipoNota=S&dataInicial=' || to_char((now() at time zone fuso)::date - 3, 'DD/MM/YYYY'));

  for n in select value -> 'nota_fiscal' from jsonb_array_elements(coalesce(ret -> 'notas_fiscais', '[]')) loop
    pedido := n ->> 'numero_ecommerce';
    idn := n ->> 'id';
    continue when coalesce(pedido, '') = ''
      or not exists (select 1 from avisos.enviados where id = 'aguarda_nf:' || pedido);

    if (n ->> 'situacao')::int in (6, 7) then
      precisa_pdf := true;

    elsif (n ->> 'situacao')::int = 5
          and not exists (select 1 from avisos.enviados where id = 'nfrej:' || idn) then
      perform avisos.telegram('NF ' || (n ->> 'numero') || ' do pedido #' || pedido
        || ' foi rejeitada pela SEFAZ. Abrir a nota na Olist para ver o motivo e corrigir.');
      insert into avisos.enviados (id, tipo) values ('nfrej:' || idn, 'nota rejeitada');

    elsif (n ->> 'situacao')::int = 1 then
      -- O plano da Olist gera a nota mas não transmite (confirmado com o
      -- pedido #1144, 07/10/2026). Manda para a SEFAZ como o botão
      -- "Autorizar no SEFAZ"; a autorizada entra na próxima volta e vira PDF.
      -- Até 3 tentativas, com 4 minutos entre elas: a NF 184 (16/11) não
      -- transmitiu na primeira e ficou parada até um clique manual. Cada
      -- resposta da Olist fica em avisos.nf_tentativas; a linha é gravada
      -- antes da chamada para a tentativa contar mesmo se a função cair.
      insert into avisos.enviados (id, tipo) values ('nfpend:' || idn, 'nota pendente') on conflict do nothing;
      select count(*), max(em) into tentativas, ultima from avisos.nf_tentativas where id_nota = idn;

      if tentativas = 0 or (tentativas < 3 and ultima < now() - interval '4 minutes') then
        tentativas := tentativas + 1;
        insert into avisos.nf_tentativas (id_nota, numero, pedido, tentativa)
        values (idn, n ->> 'numero', pedido, tentativas);
        begin
          resp := left(avisos.olist('nota.fiscal.emitir', 'enviarEmail=N&id=' || idn)::text, 2000);
        exception when others then
          resp := 'ERRO: ' || left(sqlerrm, 1990);
        end;
        update avisos.nf_tentativas set resposta = resp where id_nota = idn and tentativa = tentativas;

      elsif tentativas >= 3 and ultima < now() - interval '4 minutes'
            and not exists (select 1 from avisos.enviados where id = 'nfpend_aviso:' || idn) then
        select resposta into resp from avisos.nf_tentativas
        where id_nota = idn order by tentativa desc limit 1;
        perform avisos.telegram('NF ' || (n ->> 'numero') || ' do pedido #' || pedido
          || ' continua pendente depois de 3 tentativas de mandar para a SEFAZ. Autorizar na Olist: Vendas > Notas fiscais > autorizar pendentes.'
          || E'\nÚltima resposta da Olist: ' || left(coalesce(resp, 'sem resposta'), 250));
        insert into avisos.enviados (id, tipo) values ('nfpend_aviso:' || idn, 'nota pendente avisada');
      end if;
    end if;
  end loop;

  -- Um disparo cobre todas as notas autorizadas; espera 10 minutos antes de
  -- disparar de novo, para o GitHub ter tempo de mandar e tirar as marcas.
  if precisa_pdf then
    select em into ultimo from avisos.estado where chave = 'danfe_disparo';
    if ultimo is null or ultimo < now() - interval '10 minutes' then
      perform avisos.disparar_danfe();
      insert into avisos.estado (chave, valor, em) values ('danfe_disparo', now()::text, now())
      on conflict (chave) do update set valor = excluded.valor, em = now();
    end if;
  end if;
end $$;

-- Calendário de postagem: dia útil é segunda a sexta fora dos feriados
-- nacionais (a mesma lista de avisos/envios.py; Correios e loja parados).
create or replace function avisos.dia_util(d date) returns boolean
language sql immutable as $$
  select extract(isodow from d) < 6 and d <> all (array[
    '2026-01-01','2026-02-16','2026-02-17','2026-04-03','2026-04-21','2026-05-01',
    '2026-06-04','2026-09-07','2026-10-12','2026-11-02','2026-11-15','2026-11-20','2026-12-25',
    '2027-01-01','2027-02-08','2027-02-09','2027-03-26','2027-04-21','2027-05-01',
    '2027-05-27','2027-09-07','2027-10-12','2027-11-02','2027-11-15','2027-11-20','2027-12-25'
  ]::date[])
$$;

create or replace function avisos.somar_dias_uteis(d date, n int) returns date
language plpgsql immutable as $$
declare r date := d; faltam int := n;
begin
  while faltam > 0 loop
    r := r + 1;
    if avisos.dia_util(r) then faltam := faltam - 1; end if;
  end loop;
  return r;
end $$;

-- Status dos pedidos para o fechamento (12/10/2026, pedido do Pedro): o que
-- tem de ser postado no próximo dia útil, o que está atrasado e o que está
-- em produção. Prazo de postagem: pago em dia útil até 12h, posta no mesmo
-- dia; depois disso, no fim de semana ou no feriado, no dia útil seguinte.
-- Peça sob encomenda soma os dias úteis de produção escritos na descrição
-- ("produzida em até 10 dias úteis", "Prazo de produção 10 dias úteis").
-- Tamanho sob encomenda em peça com outros prontos vem do SKU (ENC8-...).
-- Postado é pedido marcado como enviado na Shopify, o que a baixa faz quando
-- os Correios registram a coleta, ou com baixa anotada em avisos.enviados.
drop function if exists avisos.status_pedidos();
-- `alvo` é o dia de postagem que a mensagem olha: hoje na mensagem das 12h,
-- o próximo dia útil no fechamento das 23h. Prazo antes do alvo é atraso.
create or replace function avisos.status_pedidos(alvo date default null) returns text
language plpgsql security definer set search_path = extensions, public as $$
declare
  fuso constant text := 'America/Sao_Paulo';
  hoje date := (now() at time zone fuso)::date;
  amanha date := coalesce(alvo, avisos.somar_dias_uteis(hoje, 1));
  dias text[] := array['seg', 'ter', 'qua', 'qui', 'sex', 'sáb', 'dom'];
  d jsonb; postar text := ''; atraso text := ''; producao text := '';
  n_postar int := 0; n_atraso int := 0; n_producao int := 0;
  r record;
begin
  d := avisos.shopify($q$
    query($q: String!) {
      orders(first: 100, sortKey: CREATED_AT, query: $q) {
        nodes { name createdAt cancelledAt test
          shippingAddress { name } customer { displayName }
          shippingLines(first: 1) { nodes { title } }
          lineItems(first: 20) { nodes { sku product { descriptionHtml } } }
          customAttributes { key value } }
      }
    }$q$, jsonb_build_object('q', 'fulfillment_status:unfulfilled financial_status:paid created_at:>='
                              || to_char(hoje - 90, 'YYYY-MM-DD')));
  for r in
    with p as (
      select n ->> 'name' as nome,
             (n ->> 'createdAt')::timestamptz at time zone fuso as quando,
             initcap(lower(coalesce(n -> 'shippingAddress' ->> 'name', n -> 'customer' ->> 'displayName', ''))) as cliente,
             coalesce(n -> 'shippingLines' -> 'nodes' -> 0 ->> 'title', '')
               || case when avisos.presente(n) then ' · PARA PRESENTE' else '' end as frete,
             -- Data fixa (etiqueta.DATA_FIXA): compra de 30/12 a 11/01, Bijou e Froufrou
             -- postam em 18/01 e Loulou em 20/01, no lugar dos dias de produção.
             (select coalesce(max(case when li ->> 'sku' ~* '^(ENC10-(BIJOU|FROUFROU)|ENC15-LOULOU)-'
                       and ((n ->> 'createdAt')::timestamptz at time zone fuso)::date between date '2026-12-30' and date '2027-01-11'
                  then (select count(*)::int
                        from generate_series(((n ->> 'createdAt')::timestamptz at time zone fuso)::date + 1,
                                             case when li ->> 'sku' ~* '^ENC15-' then date '2027-01-20' else date '2027-01-18' end,
                                             interval '1 day') x
                        where avisos.dia_util(x::date))
                  else greatest((regexp_match(
                        replace(replace(regexp_replace(li -> 'product' ->> 'descriptionHtml', '<[^>]+>', ' ', 'g'),
                                        '&nbsp;', ' '), chr(160), ' '),
                        'produ[^.]{0,80}?([0-9]+)\s*dias?\s+úteis', 'i'))[1]::int,
                        -- Bolsas a pronta entrega desde 13/12/2026: SKU ENC10 sem produção (etiqueta.SKU_PRONTA).
                        -- Só para pedido a partir de 10/12; o de antes segue com o prazo de produção (#1207).
                        -- Relicário Vinho PP e P (ENC8) em estoque desde 19/12 (etiqueta.PRONTAS_DESDE); o #1214 segue.
                        case when (li ->> 'sku' !~* '^ENC10-RELIQUIA-'
                                   or (n ->> 'createdAt')::timestamptz at time zone 'America/Sao_Paulo' < date '2026-12-10')
                              and (li ->> 'sku' !~* '^ENC8-RELICARIO-VINHO-'
                                   or (n ->> 'createdAt')::timestamptz at time zone 'America/Sao_Paulo' < date '2026-12-19')
                              -- Bellagio (ENC13) em estoque desde 22/12.
                              and (li ->> 'sku' !~* '^ENC13-BELLAGIO-'
                                   or (n ->> 'createdAt')::timestamptz at time zone 'America/Sao_Paulo' < date '2026-12-22')
                             then (regexp_match(li ->> 'sku', '^ENC([0-9]+)-', 'i'))[1]::int end) end), 0)
                from jsonb_array_elements(n -> 'lineItems' -> 'nodes') li) as dias_producao
      from jsonb_array_elements(d -> 'orders' -> 'nodes') n
      where n ->> 'cancelledAt' is null and not coalesce((n ->> 'test')::boolean, false)
        and not exists (select 1 from avisos.enviados e
                        where e.id = 'baixa:' || ltrim(n ->> 'name', '#') and e.tipo like 'enviado%')
      -- Seleção de influenciadora (07/12/2026): não tem pedido na Shopify; entra
      -- pelo convite processado, até a baixa marcar a postagem (envios.py).
      union all
      select '#' || c.pedido, c.enviado_em at time zone fuso,
             initcap(lower(coalesce(c.dados ->> 'nome', c.nome))) || ' (seleção)', c.frete, coalesce(c.dias_producao, 0)
      from campanha.influ_convites c
      where c.processado_em is not null and c.pedido like 'INF%' and not c.teste and c.cancelado_em is null
        and not exists (select 1 from avisos.enviados e where e.id = 'baixa:' || c.pedido and e.tipo like 'enviado%')
    ), b as (
      -- Sob encomenda conta a produção a partir do dia da compra, sem o corte
      -- das 12h: é a mesma conta do checkout (Frenet, 13/10/2026), postar em
      -- compra + dias de produção. O corte vale só para peça pronta.
      select *, case when dias_producao > 0 then quando::date
                     when avisos.dia_util(quando::date) and extract(hour from quando) < 12
                     then quando::date else avisos.somar_dias_uteis(quando::date, 1) end as base
      from p
    )
    -- Envio a partir de 16/12 (campanha/envio_1612.py, 10/12/2026): pedido feito
    -- depois do aviso no site não posta antes disso. O que já estava atrasado segue.
    -- Envio a partir de 12/01/2027 para compra desde 30/12 (etiqueta.TRAVAS_ENVIO).
    select *, case when quando::date >= date '2026-12-30'
                   then greatest(avisos.somar_dias_uteis(base, dias_producao), date '2027-01-12')
                   when quando::date >= date '2026-12-10'
                   then greatest(avisos.somar_dias_uteis(base, dias_producao), date '2026-12-16')
                   else avisos.somar_dias_uteis(base, dias_producao) end as prazo
    from b order by 7, 1
  loop
    if r.prazo < amanha then
      n_atraso := n_atraso + 1;
      atraso := atraso || E'\n- ' || r.nome || ' ' || r.cliente || ' · era até ' || to_char(r.prazo, 'DD/MM');
    elsif r.prazo = amanha then
      n_postar := n_postar + 1;
      postar := postar || E'\n- ' || r.nome || ' ' || r.cliente || case when r.frete <> '' then ' · ' || r.frete else '' end;
    else
      n_producao := n_producao + 1;
      producao := producao || E'\n- ' || r.nome || ' ' || r.cliente || ' · postar até ' || to_char(r.prazo, 'DD/MM');
    end if;
  end loop;
  return E'Status dos pedidos'
    || E'\nPara postar ' || case when amanha = hoje then 'hoje, ' else '' end
      || dias[extract(isodow from amanha)::int] || ' ' || to_char(amanha, 'DD/MM') || ': '
      || n_postar || postar
    || E'\nAtrasados: ' || n_atraso || atraso
    || case when n_producao > 0 then E'\nSob encomenda, em produção: ' || n_producao || producao else '' end;
end $$;

-- Peça ativa no site que não existe na Olist, 17/10/2026. A Olist não recebe
-- produto novo sozinha: o pedido entra com o item sem cadastro e sem NCM, e a
-- nota trava "pendente" (foi o Monet Névoa, nota 000155). O fechamento avisa
-- antes da primeira venda. Compara pelo nome, como a Olist casa os anúncios.
create or replace function avisos.produtos_fora_da_olist() returns text
language plpgsql security definer set search_path = extensions, public as $$
declare o jsonb; d jsonb; pag int := 1; total int; nomes text[] := '{}'; faltam text[];
begin
  loop
    o := avisos.olist('produtos.pesquisa', 'pesquisa=&pagina=' || pag);
    total := coalesce((o ->> 'numero_paginas')::int, 1);
    nomes := nomes || array(select lower(btrim(p -> 'produto' ->> 'nome'))
                            from jsonb_array_elements(coalesce(o -> 'produtos', '[]')) p);
    exit when pag >= total or pag >= 20;
    pag := pag + 1;
  end loop;
  d := avisos.shopify($q$ query { products(first: 250, query: "status:active") { nodes { title } } } $q$);
  select array_agg(t order by t) into faltam from (
    select n ->> 'title' as t from jsonb_array_elements(coalesce(d -> 'products' -> 'nodes', '[]')) n
    where not (lower(btrim(n ->> 'title')) = any(nomes))) x;
  if faltam is null then
    return '';
  end if;
  return 'Peças ativas no site que não estão na Olist (a nota delas trava sem NCM):'
    || E'\n- ' || array_to_string(faltam, E'\n- ')
    || E'\nNa Olist: Produtos > mais ações > receber produtos do e-commerce, só anúncios novos, com o NCM.';
end $$;

-- Fechamento do dia, só site (vendas da loja física não passam pela Shopify).
-- Pedido com a etiqueta link-stone é venda paga no link da Stone, criado só para
-- ter nota e etiqueta (shopify_client.criar_pedido_link); não é venda do site.
create or replace function avisos.fechamento() returns text
language plpgsql security definer set search_path = extensions, public as $$
declare
  fuso constant text := 'America/Sao_Paulo';
  hoje date := (now() at time zone fuso)::date;
  ini_semana date := date_trunc('week', hoje)::date;
  ini_mes date := date_trunc('month', hoje)::date;
  -- A semana pode começar no mês anterior: busca desde o que vier primeiro.
  desde text := to_char((least(ini_mes, ini_semana)::timestamp at time zone fuso) at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"');
  d jsonb; texto text;
  dias text[] := array['segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado', 'domingo'];
  meses text[] := array['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho',
                        'agosto', 'setembro', 'outubro', 'novembro', 'dezembro'];
  h_n int; h_v numeric; s_n int; s_v numeric; m_n int; m_v numeric; carrinhos int; falta text;
begin
  d := avisos.shopify($q$
    query($q: String!) {
      orders(first: 250, sortKey: CREATED_AT, reverse: true, query: $q) {
        nodes { createdAt test cancelledAt currentTotalPriceSet { shopMoney { amount } } }
      }
    }$q$, jsonb_build_object('q', 'created_at:>=' || desde || ' tag_not:link-stone'));
  with p as (
    select ((n ->> 'createdAt')::timestamptz at time zone fuso)::date as dia,
           (n -> 'currentTotalPriceSet' -> 'shopMoney' ->> 'amount')::numeric as valor
    from jsonb_array_elements(d -> 'orders' -> 'nodes') n
    where n ->> 'cancelledAt' is null and not coalesce((n ->> 'test')::boolean, false)
  )
  select count(*) filter (where dia = hoje), coalesce(sum(valor) filter (where dia = hoje), 0),
         count(*) filter (where dia >= ini_semana), coalesce(sum(valor) filter (where dia >= ini_semana), 0),
         count(*) filter (where dia >= ini_mes), coalesce(sum(valor) filter (where dia >= ini_mes), 0)
    into h_n, h_v, s_n, s_v, m_n, m_v
  from p;

  d := avisos.shopify($q$
    query($q: String!) {
      abandonedCheckouts(first: 100, query: $q) { nodes { createdAt } }
    }$q$, jsonb_build_object('q', 'created_at:>=' || to_char((hoje::timestamp at time zone fuso) at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')));
  carrinhos := jsonb_array_length(coalesce(d -> 'abandonedCheckouts' -> 'nodes', '[]'));

  texto := 'Fechamento de ' || dias[extract(isodow from hoje)::int] || ', ' || to_char(hoje, 'DD/MM') || ' (site)'
    || E'\n\nHoje: ' || h_n || case when h_n = 1 then ' pedido' else ' pedidos' end || ' · ' || avisos.brl(h_v)
    || E'\nSemana (desde segunda ' || to_char(ini_semana, 'DD/MM') || '): ' || s_n
      || case when s_n = 1 then ' pedido' else ' pedidos' end || ' · ' || avisos.brl(s_v)
    || E'\nMês (' || meses[extract(month from hoje)::int] || '): ' || m_n
      || case when m_n = 1 then ' pedido' else ' pedidos' end || ' · ' || avisos.brl(m_v)
      || case when m_n > 0 then ' · ticket ' || avisos.brl(round(m_v / m_n, 2)) else '' end
    || E'\n\nCarrinhos abandonados hoje: ' || carrinhos;
  -- O status vem num bloco próprio; se a consulta falhar, o fechamento sai assim mesmo.
  begin
    texto := texto || E'\n\n' || avisos.status_pedidos();
  exception when others then
    texto := texto || E'\n\nStatus dos pedidos: não consegui montar (' || left(sqlerrm, 120) || ')';
  end;
  -- Só aparece quando falta alguma peça; falha na conferência não segura o fechamento.
  begin
    falta := avisos.produtos_fora_da_olist();
    if falta <> '' then
      texto := texto || E'\n\n' || falta;
    end if;
  exception when others then
    null;
  end;
  perform avisos.telegram(texto);
  return texto;
end $$;

-- Agenda. 02h UTC é 23h em Brasília (sem horário de verão).
select cron.schedule('annis-avisos', '*/2 * * * *', 'select avisos.checar()');
select cron.schedule('annis-fechamento', '0 2 * * *', 'select avisos.fechamento()');
select cron.schedule('annis-envios', '5 15 * * 1-5', 'select avisos.disparar_envios()');
-- 9h, 17h e 20h de Brasília, de segunda a sábado: a postagem aparece nos Correios ao longo do dia.
select cron.schedule('annis-baixa', '0 12,20,23 * * 1-6', 'select avisos.disparar_baixa()');
-- Visita ao painel a cada 2 horas (acordar.yml), 29/10/2026: o agendador do
-- GitHub pulou quase todas as execuções do primeiro dia; o pg_cron não pula.
select cron.schedule('annis-acordar', '17 */2 * * *', 'select avisos.disparar_workflow(''acordar.yml'', null)');
