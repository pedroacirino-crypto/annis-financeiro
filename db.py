"""
Banco de dados local SQLite para persistir operações de saldo e recebíveis.
Usa upsert por id para evitar duplicação em sincronizações repetidas.
"""

import sqlite3
import os
from datetime import date, timedelta
from typing import List


def _next_day(day_str: str) -> str:
    """Retorna o dia seguinte (YYYY-MM-DD) para limite exclusivo de intervalo."""
    return (date.fromisoformat(day_str[:10]) + timedelta(days=1)).isoformat()

DB_PATH = os.path.join(os.path.dirname(__file__), "dados.db")


def _conn():
    return sqlite3.connect(DB_PATH)


def init_db():
    """Cria as tabelas se não existirem."""
    con = _conn()
    cur = con.cursor()
    cur.executescript("""
        CREATE TABLE IF NOT EXISTS balance_operations (
            id TEXT PRIMARY KEY,
            status TEXT,
            type TEXT,
            amount INTEGER,
            fee INTEGER,
            created_at TEXT,
            recipient_id TEXT,
            movement_object_id TEXT,
            movement_object_type TEXT,
            raw_json TEXT
        );

        CREATE TABLE IF NOT EXISTS payables (
            id TEXT PRIMARY KEY,
            status TEXT,
            type TEXT,
            amount INTEGER,
            fee INTEGER,
            created_at TEXT,
            payment_date TEXT,
            recipient_id TEXT,
            payment_method TEXT,
            charge_id TEXT,
            order_id TEXT,
            installment INTEGER,
            anticipation_fee INTEGER DEFAULT 0,
            raw_json TEXT
        );

        CREATE TABLE IF NOT EXISTS charges (
            id TEXT PRIMARY KEY,
            code TEXT,
            status TEXT,
            payment_method TEXT,
            amount INTEGER,
            paid_amount INTEGER,
            installments INTEGER,
            customer_name TEXT,
            created_at TEXT,
            paid_at TEXT,
            raw_json TEXT
        );

        CREATE TABLE IF NOT EXISTS abandoned_checkouts (
            id TEXT PRIMARY KEY,
            nome TEXT,
            criado_em TEXT,
            url_recuperacao TEXT,
            valor INTEGER,
            cliente TEXT,
            email TEXT,
            telefone TEXT,
            pedidos_anteriores INTEGER,
            itens TEXT,
            raw_json TEXT
        );

        CREATE TABLE IF NOT EXISTS shopify_orders (
            id TEXT PRIMARY KEY,
            numero TEXT,
            criado_em TEXT,
            email TEXT,
            cliente TEXT,
            cidade TEXT,
            uf TEXT,
            itens TEXT,
            cupom TEXT,
            total INTEGER,
            situacao TEXT,
            cep TEXT,
            telefone TEXT,
            raw_json TEXT
        );

        CREATE TABLE IF NOT EXISTS sync_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            synced_at TEXT DEFAULT (datetime('now')),
            table_name TEXT,
            records_upserted INTEGER
        );
    """)

    # Migração para bancos criados antes da coluna anticipation_fee existir.
    cols = {r[1] for r in cur.execute("PRAGMA table_info(payables)")}
    if "anticipation_fee" not in cols:
        cur.execute("ALTER TABLE payables ADD COLUMN anticipation_fee INTEGER DEFAULT 0")
    cur.execute("""
        UPDATE payables
           SET anticipation_fee = COALESCE(json_extract(raw_json, '$.anticipation_fee'), 0)
         WHERE COALESCE(anticipation_fee, 0) = 0
    """)

    # `liquidation_arrangement_id` é o que liga uma liquidação de antecipação
    # ao recebível que ela pagou, sem isso o extrato só consegue dizer
    # "liquidação de recebíveis", sem apontar a venda.
    if "arranjo" not in cols:
        cur.execute("ALTER TABLE payables ADD COLUMN arranjo TEXT")
    cur.execute("""
        UPDATE payables
           SET arranjo = json_extract(raw_json, '$.liquidation_arrangement_id')
         WHERE arranjo IS NULL
    """)
    # E-mail do cliente: chave de cruzamento com o checkout abandonado muito
    # mais confiável que o nome, que varia com acento e grafia.
    if "customer_email" not in {r[1] for r in cur.execute("PRAGMA table_info(charges)")}:
        cur.execute("ALTER TABLE charges ADD COLUMN customer_email TEXT")
    cur.execute("""
        UPDATE charges
           SET customer_email = lower(json_extract(raw_json, '$.customer.email'))
         WHERE customer_email IS NULL
    """)

    # Cupom que a própria cliente digitou no checkout. Sem guardar isso, a
    # mensagem de recuperação oferecia VOLTE5 para quem já tinha FRETEGRATIS,
    # que costuma valer mais e não acumula, ou seja, oferecia uma piora.
    cols_ab = {r[1] for r in cur.execute("PRAGMA table_info(abandoned_checkouts)")}
    if "cupom" not in cols_ab:
        cur.execute("ALTER TABLE abandoned_checkouts ADD COLUMN cupom TEXT")
    if "desconto" not in cols_ab:
        cur.execute("ALTER TABLE abandoned_checkouts ADD COLUMN desconto INTEGER DEFAULT 0")
    # Cidade veio depois: o carrinho abandonado sabe para onde ia a compra, e
    # é o que permite mostrar cidade na venda recusada, que não vira pedido.
    if "cidade" not in cols_ab:
        cur.execute("ALTER TABLE abandoned_checkouts ADD COLUMN cidade TEXT")
    if "uf" not in cols_ab:
        cur.execute("ALTER TABLE abandoned_checkouts ADD COLUMN uf TEXT")

    cols_ped = {r[1] for r in cur.execute("PRAGMA table_info(shopify_orders)")}
    if "cep" not in cols_ped:
        cur.execute("ALTER TABLE shopify_orders ADD COLUMN cep TEXT")
    # O telefone do pedido veio depois: é o que permite chamar no WhatsApp
    # quem gerou o pedido e não pagou.
    if "telefone" not in cols_ped:
        cur.execute("ALTER TABLE shopify_orders ADD COLUMN telefone TEXT")

    cols_op = {r[1] for r in cur.execute("PRAGMA table_info(balance_operations)")}
    if "arranjo" not in cols_op:
        cur.execute("ALTER TABLE balance_operations ADD COLUMN arranjo TEXT")
    cur.execute("""
        UPDATE balance_operations
           SET arranjo = json_extract(raw_json, '$.movement_object.liquidation_arrangement_id')
         WHERE arranjo IS NULL
    """)

    con.commit()
    con.close()


def upsert_balance_operations(items: List[dict]) -> int:
    """Insere ou atualiza operações de saldo. Retorna quantidade upserted."""
    import json
    con = _conn()
    cur = con.cursor()
    count = 0
    for item in items:
        mov = item.get("movement_object", {}) or {}
        cur.execute("""
            INSERT INTO balance_operations
                (id, status, type, amount, fee, created_at, recipient_id,
                 movement_object_id, movement_object_type, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status=excluded.status,
                type=excluded.type,
                amount=excluded.amount,
                fee=excluded.fee,
                created_at=excluded.created_at,
                recipient_id=excluded.recipient_id,
                movement_object_id=excluded.movement_object_id,
                movement_object_type=excluded.movement_object_type,
                raw_json=excluded.raw_json
        """, (
            item.get("id", ""),
            item.get("status", ""),
            item.get("type", ""),
            item.get("amount", 0),
            item.get("fee", 0),
            item.get("created_at", ""),
            item.get("recipient_id", ""),
            mov.get("id", ""),
            mov.get("object", ""),
            json.dumps(item, ensure_ascii=False),
        ))
        count += 1
    con.commit()
    con.close()
    _log_sync("balance_operations", count)
    return count


def upsert_payables(items: List[dict]) -> int:
    """Insere ou atualiza recebíveis. Retorna quantidade upserted."""
    import json
    con = _conn()
    cur = con.cursor()
    count = 0
    for item in items:
        cur.execute("""
            INSERT INTO payables
                (id, status, type, amount, fee, created_at, payment_date,
                 recipient_id, payment_method, charge_id, order_id, installment,
                 anticipation_fee, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status=excluded.status,
                type=excluded.type,
                amount=excluded.amount,
                fee=excluded.fee,
                created_at=excluded.created_at,
                payment_date=excluded.payment_date,
                recipient_id=excluded.recipient_id,
                payment_method=excluded.payment_method,
                charge_id=excluded.charge_id,
                order_id=excluded.order_id,
                installment=excluded.installment,
                anticipation_fee=excluded.anticipation_fee,
                raw_json=excluded.raw_json
        """, (
            item.get("id", ""),
            item.get("status", ""),
            item.get("type", ""),
            item.get("amount", 0),
            item.get("fee", 0),
            item.get("created_at", ""),
            item.get("payment_date", ""),
            item.get("recipient_id", ""),
            item.get("payment_method", ""),
            item.get("charge_id", ""),
            item.get("order_id", ""),
            item.get("installment", 1),
            item.get("anticipation_fee", 0) or 0,
            json.dumps(item, ensure_ascii=False),
        ))
        count += 1
    con.commit()
    con.close()
    _log_sync("payables", count)
    return count


def upsert_charges(items: List[dict]) -> int:
    """Insere ou atualiza cobranças (vendas). Retorna quantidade upserted."""
    import json
    con = _conn()
    cur = con.cursor()
    count = 0
    for item in items:
        lt = item.get("last_transaction") or {}
        cust = item.get("customer") or {}
        cur.execute("""
            INSERT INTO charges
                (id, code, status, payment_method, amount, paid_amount,
                 installments, customer_name, created_at, paid_at, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                code=excluded.code,
                status=excluded.status,
                payment_method=excluded.payment_method,
                amount=excluded.amount,
                paid_amount=excluded.paid_amount,
                installments=excluded.installments,
                customer_name=excluded.customer_name,
                created_at=excluded.created_at,
                paid_at=excluded.paid_at,
                raw_json=excluded.raw_json
        """, (
            item.get("id", ""),
            item.get("code", ""),
            item.get("status", ""),
            item.get("payment_method", ""),
            item.get("amount", 0),
            item.get("paid_amount", 0) or 0,
            lt.get("installments") or 1,
            cust.get("name", ""),
            item.get("created_at", ""),
            item.get("paid_at", "") or "",
            json.dumps(item, ensure_ascii=False),
        ))
        count += 1
    con.commit()
    con.close()
    _log_sync("charges", count)
    return count


def upsert_pedidos(itens: List[dict]) -> int:
    """Grava pedidos da Shopify: é de onde saem peça, tamanho e cidade.

    A Pagar.me não tem nada disso. Ela guarda o dinheiro, não o que foi
    vendido nem para onde foi: das 78 cobranças pagas, zero têm endereço.
    """
    import json
    con = _conn()
    cur = con.cursor()
    n = 0
    for it in itens:
        c = it.get("customer") or {}
        end = it.get("shippingAddress") or {}
        partes = []
        for li in ((it.get("lineItems") or {}).get("nodes") or []):
            opcoes = ((li.get("variant") or {}).get("selectedOptions")) or []
            detalhe = "/".join(o.get("value", "") for o in opcoes if o.get("value"))
            partes.append(
                f"{li.get('quantity')}x {li.get('title')}"
                + (f" ({detalhe})" if detalhe else "")
            )
        total = (it.get("totalPriceSet") or {}).get("shopMoney", {}).get("amount") or "0"
        cur.execute("""
            INSERT INTO shopify_orders
                (id, numero, criado_em, email, cliente, cidade, uf, itens,
                 cupom, total, situacao, cep, telefone, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                numero=excluded.numero, criado_em=excluded.criado_em,
                email=excluded.email, cliente=excluded.cliente,
                cidade=excluded.cidade, uf=excluded.uf, itens=excluded.itens,
                cupom=excluded.cupom, total=excluded.total,
                situacao=excluded.situacao, cep=excluded.cep,
                telefone=excluded.telefone, raw_json=excluded.raw_json
        """, (
            it.get("id", ""),
            it.get("name", ""),
            it.get("createdAt", ""),
            (c.get("email") or "").strip().lower(),
            (c.get("displayName") or "").strip(),
            (end.get("city") or "").strip(),
            (end.get("provinceCode") or end.get("province") or "").strip(),
            ", ".join(partes),
            ", ".join(it.get("discountCodes") or []),
            int(round(float(total) * 100)),
            it.get("displayFinancialStatus", ""),
            (end.get("zip") or "").strip(),
            (c.get("phone") or end.get("phone")
             or (it.get("billingAddress") or {}).get("phone") or "").strip(),
            json.dumps(it, ensure_ascii=False),
        ))
        n += 1
    con.commit()
    con.close()
    _log_sync("shopify_orders", n)
    return n


def pedidos_para_nuvem() -> "list[dict]":
    """Pedidos locais no formato que o banco da nuvem espera."""
    con = _conn()
    con.row_factory = sqlite3.Row
    linhas = con.execute(
        "SELECT numero, criado_em, email, cliente, cidade, uf, itens, cupom,"
        " total, situacao, cep, raw_json FROM shopify_orders WHERE numero != ''"
    ).fetchall()
    con.close()
    import json
    import shopify_client
    # getattr: o Streamlit Cloud às vezes segura o módulo antigo depois do
    # deploy, e um import direto derrubava a tela (já aconteceu com memo.mudou).
    TAG_LINK = getattr(shopify_client, "TAG_LINK", "link-stone")
    saida = []
    for l in linhas:
        p = dict(l)
        try:
            tags = json.loads(p.pop("raw_json") or "{}").get("tags") or []
        except Exception:
            tags = []
        # Venda do link da Stone que virou pedido só para ter nota e etiqueta:
        # o dinheiro dela já entra pela Stone (ver criar_pedido_link).
        p["origem"] = "link" if TAG_LINK in tags else "shopify"
        saida.append(p)
    return saida


def alcance_pedidos() -> str:
    """Data do pedido mais antigo que a Shopify deixa ver. '' se não houver."""
    con = _conn()
    r = con.execute("SELECT MIN(substr(criado_em,1,10)) FROM shopify_orders").fetchone()
    con.close()
    return (r[0] or "") if r else ""


def upsert_abandonados(itens: List[dict]) -> int:
    """Grava checkouts abandonados vindos da Shopify."""
    import json
    con = _conn()
    cur = con.cursor()
    n = 0
    for it in itens:
        c = it.get("customer") or {}
        linhas = (it.get("lineItems") or {}).get("nodes") or []
        itens_txt = ", ".join(
            f"{li.get('quantity')}x {li.get('title')}" for li in linhas
        )
        valor = it.get("totalPriceSet", {}).get("shopMoney", {}).get("amount") or "0"
        desconto = (it.get("totalDiscountSet") or {}).get("shopMoney", {}).get("amount") or "0"
        cur.execute("""
            INSERT INTO abandoned_checkouts
                (id, nome, criado_em, url_recuperacao, valor, cliente, email,
                 telefone, pedidos_anteriores, itens, cupom, desconto,
                 cidade, uf, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                nome=excluded.nome, criado_em=excluded.criado_em,
                url_recuperacao=excluded.url_recuperacao, valor=excluded.valor,
                cliente=excluded.cliente, email=excluded.email,
                telefone=excluded.telefone,
                pedidos_anteriores=excluded.pedidos_anteriores,
                itens=excluded.itens, cupom=excluded.cupom,
                desconto=excluded.desconto, cidade=excluded.cidade,
                uf=excluded.uf, raw_json=excluded.raw_json
        """, (
            it.get("id", ""),
            it.get("name", ""),
            it.get("createdAt", ""),
            it.get("abandonedCheckoutUrl", ""),
            int(round(float(valor) * 100)),
            (c.get("displayName") or "").strip(),
            (c.get("email") or "").strip().lower(),
            # O telefone quase nunca está no cadastro do cliente; vem do
            # endereço, que o checkout exige. Consultar só customer.phone dá a
            # impressão errada de que a loja não coleta telefone.
            ((c.get("phone") or "")
             or ((it.get("shippingAddress") or {}).get("phone") or "")
             or ((it.get("billingAddress") or {}).get("phone") or "")).strip(),
            c.get("numberOfOrders") or 0,
            itens_txt,
            # A Shopify devolve lista; na prática vem no máximo um cupom.
            ", ".join(it.get("discountCodes") or []),
            int(round(float(desconto) * 100)),
            (((it.get("shippingAddress") or {}).get("city")
              or (it.get("billingAddress") or {}).get("city")) or "").strip(),
            (((it.get("shippingAddress") or {}).get("provinceCode")
              or (it.get("shippingAddress") or {}).get("province")
              or (it.get("billingAddress") or {}).get("provinceCode")) or "").strip(),
            json.dumps(it, ensure_ascii=False),
        ))
        n += 1
    con.commit()
    con.close()
    _log_sync("abandoned_checkouts", n)
    return n


def _palavras(t) -> set:
    import unicodedata
    t = unicodedata.normalize("NFD", (t or "").lower())
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn")
    for sep in "._-+0123456789":
        t = t.replace(sep, " ")
    return {w for w in t.split() if len(w) > 2}


def quem_recebe_diferente(email: str, nome: str) -> "str | None":
    """Nome de quem recebeu os pedidos deste e-mail, quando não é a pessoa do
    cadastro. Serve de alerta nos Disparos: no #1133 o cadastro é do Gustavo
    (quem pagou), mas o e-mail e o telefone são da Lígia, que recebeu
    (09/10/2026). O Pedro preferiu manter o nome de quem comprou e só avisar.
    """
    import json
    if not email:
        return None
    con = _conn()
    linhas = con.execute("SELECT raw_json FROM shopify_orders WHERE email = ?", (email.lower(),)).fetchall()
    con.close()
    meu = _palavras(nome)
    for (bruto,) in linhas:
        try:
            entrega = ((json.loads(bruto or "{}").get("shippingAddress") or {}).get("name") or "").strip()
        except Exception:
            continue
        if entrega and meu and not (_palavras(entrega) & meu):
            return entrega
    return None


def _normalizar(texto: str) -> str:
    """Nome comparável: sem acento, sem caixa, sem espaço duplicado.

    'Andréa Fontoura' e 'Andrea Fontoura' são a mesma pessoa para a Pagar.me e
    para a Shopify, mas não para uma comparação literal.
    """
    import unicodedata
    if not texto:
        return ""
    t = unicodedata.normalize("NFKD", texto)
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(t.lower().split())


def clientes() -> "list[dict]":
    """Uma linha por pessoa que já comprou, com quanto vale e há quanto sumiu.

    Só entra cobrança paga: quem tentou e não passou não virou cliente, e
    contá-la aqui inflaria a base com gente que a loja nunca atendeu.

    A identidade é o e-mail, que está em todas as cobranças desta base. Nome
    normalizado fica de reserva para cobrança sem e-mail. A ressalva honesta é
    que a mesma pessoa com dois e-mails conta como duas, não há como saber.

    O telefone sai do `raw_json`, onde a Pagar.me guarda o celular do
    comprador. Não tem coluna própria porque é o único lugar que precisa dele.
    """
    import json

    con = _conn()
    con.row_factory = sqlite3.Row
    # Entra cobrança paga e também cobrança estornada, que é a que foi paga e
    # depois devolvida. Sem ela a pessoa sumia da base, e a aba Recuperar
    # continuava dizendo "já comprou 1x antes", olhando o cadastro da Shopify.
    # Cancelada que nunca foi paga fica de fora: não virou compra.
    linhas = con.execute(
        "SELECT customer_name, customer_email, amount, paid_amount, created_at, "
        "code, payment_method, installments, status, paid_at, raw_json "
        "FROM charges WHERE status = 'paid' "
        "   OR (status = 'canceled' AND paid_at IS NOT NULL AND paid_at != '') "
        "ORDER BY created_at"
    ).fetchall()
    con.close()

    pessoas = {}
    for r in linhas:
        email = (r["customer_email"] or "").strip().lower()
        chave = email or "nome:" + _normalizar(r["customer_name"])
        if chave == "nome:":
            continue  # cobrança sem e-mail e sem nome: não dá para atribuir

        try:
            bruto = json.loads(r["raw_json"] or "{}")
        except Exception:
            bruto = {}
        fones = ((bruto.get("customer") or {}).get("phones") or {})
        cel = fones.get("mobile_phone") or fones.get("home_phone") or {}
        fone = f"{cel.get('country_code','')}{cel.get('area_code','')}{cel.get('number','')}"

        p = pessoas.setdefault(chave, {
            "nome": "", "email": email, "telefone": "",
            "compras": 0, "total": 0, "estornos": 0, "total_estornado": 0,
            "primeira": "", "ultima": "", "pedidos": [],
        })
        # As cobranças vêm em ordem crescente, então o último nome e telefone
        # que passam por aqui são os mais recentes que a cliente cadastrou.
        p["nome"] = (r["customer_name"] or "").strip() or p["nome"]
        p["telefone"] = fone or p["telefone"]
        valor = r["paid_amount"] or r["amount"] or 0
        dia = (r["created_at"] or "")[:10]
        estornada = r["status"] == "canceled"
        # Uma cobrança paga é um pedido: nesta base as cobranças pagas
        # correspondem a pedidos distintos, então contar cobrança é contar
        # vez que a cliente comprou, não peça nem parcela. A estornada conta
        # à parte, porque o dinheiro voltou e não pode entrar no faturamento.
        if estornada:
            p["estornos"] += 1
            p["total_estornado"] += valor
        else:
            p["compras"] += 1
            p["total"] += valor
        p["primeira"] = p["primeira"] or dia
        p["ultima"] = dia
        p["pedidos"].append({
            "dia": dia, "valor": valor, "codigo": r["code"] or "",
            "metodo": r["payment_method"] or "", "parcelas": r["installments"] or 1,
            "estornada": estornada,
            "estornada_em": (bruto.get("canceled_at") or "")[:10] if estornada else "",
        })

    # Peça, tamanho e cidade vêm da Shopify e só existem dentro da janela que
    # ela devolve. O casamento é por dia e e-mail, porque a cobrança da
    # Pagar.me e o pedido da Shopify não compartilham identificador.
    con = _conn()
    con.row_factory = sqlite3.Row
    pedidos_loja = con.execute(
        "SELECT email, cidade, uf, itens, numero, criado_em FROM shopify_orders"
    ).fetchall()
    limite_loja = (con.execute(
        "SELECT MIN(substr(criado_em,1,10)) FROM shopify_orders"
    ).fetchone() or [""])[0] or ""
    con.close()

    por_dia = {}
    for o in pedidos_loja:
        por_dia[((o["email"] or "").lower(), (o["criado_em"] or "")[:10])] = o

    # O histórico guardado fora do Streamlit entra por baixo: se a Shopify já
    # devolveu o pedido pela API, aquele vale, porque é o mais fresco. O da
    # nuvem cobre justamente o que a API não alcança mais.
    try:
        import nuvem
        for o in nuvem.ler_pedidos():
            chave_dia = ((o["email"] or "").lower(), (o["criado_em"] or "")[:10])
            por_dia.setdefault(chave_dia, o)
            if o["criado_em"] and (not limite_loja or o["criado_em"][:10] < limite_loja):
                limite_loja = o["criado_em"][:10]
    except Exception:
        pass

    # Índice por e-mail para o casamento tolerante a um dia de diferença.
    por_email = {}
    for (email_o, dia_o), o in por_dia.items():
        por_email.setdefault(email_o, []).append((dia_o, o))

    def achar_pedido(email, dia):
        """Pedido da loja correspondente à cobrança, aceitando um dia de folga.

        Cobrança e pedido nem sempre caem no mesmo dia: boleto e Pix pagos no
        dia seguinte, e tentativas de cartão que só passam de madrugada. O
        casamento exato deixava essas pessoas sem peça e sem cidade.
        """
        exato = por_dia.get((email, dia))
        if exato:
            return exato
        from datetime import date as _date
        try:
            alvo = _date.fromisoformat(dia)
        except ValueError:
            return None
        for dia_o, o in por_email.get(email, []):
            try:
                if abs((_date.fromisoformat(dia_o) - alvo).days) <= 1:
                    return o
            except ValueError:
                continue
        return None

    for chave, p in pessoas.items():
        p["cidade"] = ""
        p["uf"] = ""
        p["limite_loja"] = limite_loja
        for ped in p["pedidos"]:
            o = achar_pedido(p["email"], ped["dia"])
            ped["itens"] = o["itens"] if o else ""
            ped["numero"] = o["numero"] if o else ""
            # Distingue "a loja não devolve esse período" de "pedido sem itens".
            ped["fora_do_alcance"] = bool(limite_loja) and ped["dia"] < limite_loja
            if o and o["cidade"] and not p["cidade"]:
                p["cidade"], p["uf"] = o["cidade"], o["uf"]

    hoje = date.today()
    for p in pessoas.values():
        try:
            p["dias_sem_comprar"] = (hoje - date.fromisoformat(p["ultima"])).days
        except Exception:
            p["dias_sem_comprar"] = None

    return sorted(pessoas.values(), key=lambda p: -p["total"])


def abandonados_classificados(dias: int = 90) -> "list[dict]":
    """Checkouts abandonados cruzados com as cobranças da Pagar.me.

    O ponto da tela: a lista crua da Shopify inclui gente que abandonou e
    comprou depois. Mandar mensagem para quem já pagou constrange a cliente e
    gasta o tempo de quem atende. Aqui cada abandono é classificado:

      Já comprou           , existe cobrança paga da mesma pessoa em janela próxima
      Tentou e não passou  , tentou pagar e não passou; precisa de ajuda, não de convencimento
      Não tentou pagar     , não há cobrança nenhuma; é oportunidade de verdade

    O cruzamento é por e-mail quando existe, com nome normalizado de reserva.
    Na dúvida a linha continua aparecendo, marcada, esconder lead real custa
    mais caro que mostrar um a mais.
    """
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    cur.execute("SELECT customer_name, customer_email, amount, status, created_at, "
                "paid_at FROM charges")
    cobrancas = [dict(r) for r in cur.fetchall()]
    por_email, por_nome = {}, {}
    for c in cobrancas:
        if c["customer_email"]:
            por_email.setdefault(c["customer_email"], []).append(c)
        n = _normalizar(c["customer_name"])
        if n:
            por_nome.setdefault(n, []).append(c)

    # Pedido pago na loja também conta como compra, mesmo sem cobrança na
    # Pagar.me: é o caso de quem desistiu do site e pagou pelo link da Stone,
    # que vira pedido com a etiqueta link-stone. O cruzamento é por nome e
    # pelos últimos 9 dígitos do telefone, porque quem abandona só com
    # celular não deixa e-mail.
    def _fone(t):
        d = "".join(ch for ch in str(t or "") if ch.isdigit())
        return d[-9:] if len(d) >= 9 else ""
    cur.execute("SELECT criado_em, cliente, telefone FROM shopify_orders"
                " WHERE upper(COALESCE(situacao,'')) = 'PAID'")
    pagos_nome, pagos_fone = {}, {}
    for p in cur.fetchall():
        dia_p = (p["criado_em"] or "")[:10]
        if _normalizar(p["cliente"]):
            pagos_nome.setdefault(_normalizar(p["cliente"]), []).append(dia_p)
        if _fone(p["telefone"]):
            pagos_fone.setdefault(_fone(p["telefone"]), []).append(dia_p)

    corte = (date.today() - timedelta(days=dias)).isoformat()
    cur.execute(
        "SELECT * FROM abandoned_checkouts WHERE substr(criado_em,1,10) >= ? "
        "ORDER BY criado_em DESC", (corte,)
    )
    linhas = []
    for r in cur.fetchall():
        a = dict(r)
        candidatas = por_email.get(a["email"]) or por_nome.get(_normalizar(a["cliente"])) or []
        # Só cobranças a partir do dia do abandono: compra anterior é outra venda.
        dia = (a["criado_em"] or "")[:10]
        proximas = [c for c in candidatas if (c["created_at"] or "")[:10] >= dia]
        pedido_depois = any(d >= dia for d in (pagos_nome.get(_normalizar(a["cliente"]), [])
                                               + pagos_fone.get(_fone(a["telefone"]), [])))
        # Checkout só com celular não chega a cobrar: a Pagar.me exige e-mail e
        # a tentativa morre antes de virar cobrança, então não há "failed" para
        # cruzar. Michelle Gundi, 21/10/2026, tentou três cartões assim e a
        # tela a mostrava como quem nem tentou. O checkout passou a exigir
        # e-mail no mesmo dia; isto cobre o histórico.
        a["sem_email"] = not a["email"]

        if any(c["status"] == "paid" for c in proximas) or pedido_depois:
            a["situacao"] = "Já comprou"
        elif any(c["status"] in ("failed", "canceled") for c in proximas) or a["sem_email"]:
            a["situacao"] = "Tentou e não passou"
        else:
            a["situacao"] = "Não tentou pagar"
        a["por_email"] = bool(por_email.get(a["email"]))
        a["tentativas"] = len(proximas)
        # "Já comprou 1x antes" vem do cadastro da Shopify, que continua
        # contando pedido estornado como venda. Sem esta contagem o cartão
        # afirmava uma compra que a loja já devolveu.
        a["compras_estornadas"] = sum(
            1 for c in candidatas
            if c["status"] == "canceled" and (c["paid_at"] or "")
        )
        linhas.append(a)

    con.close()
    return linhas


def pedidos_nao_pagos(dias: int = 180) -> "list[dict]":
    """Pedido criado na loja e nunca pago: o buraco entre as duas telas.

    A Shopify só chama de carrinho abandonado quem parou ANTES de fechar o
    pedido. Quem preencheu tudo, gerou o Pix e não pagou vira pedido, então
    some de Recuperar; e como não foi pago, some de Vendas também. É a
    cliente mais quente que existe (escolheu tamanho, preencheu endereço,
    chegou no pagamento) e era a única que ninguém via. O caso da Fabiana,
    em 29/09/2026, foi o que revelou isso.

    Sai da lista quem pagou depois, pelo mesmo cruzamento da aba Recuperar,
    e quem repetiu o pedido: duas tentativas do mesmo carrinho no mesmo dia
    são uma pessoa só, não duas.

    Alcance: sem o escopo `read_all_orders` a Shopify só devolve os últimos
    60 dias, então a fila enxerga esse período mesmo com `dias` maior. Para
    uma fila de trabalho isso basta; pedido vencido de seis meses atrás não
    se recupera por WhatsApp.
    """
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    cur.execute("SELECT customer_name, customer_email, status, created_at FROM charges")
    cobrancas = [dict(r) for r in cur.fetchall()]
    por_email, por_nome = {}, {}
    for c in cobrancas:
        if c["customer_email"]:
            por_email.setdefault(c["customer_email"], []).append(c)
        n = _normalizar(c["customer_name"])
        if n:
            por_nome.setdefault(n, []).append(c)

    corte = (date.today() - timedelta(days=dias)).isoformat()
    cur.execute(
        "SELECT * FROM shopify_orders WHERE substr(criado_em,1,10) >= ?"
        " AND upper(COALESCE(situacao,'')) NOT IN ('PAID','REFUNDED','PARTIALLY_REFUNDED')"
        " ORDER BY criado_em DESC", (corte,)
    )
    linhas, vistos = [], set()
    for r in cur.fetchall():
        p = dict(r)
        dia = (p["criado_em"] or "")[:10]
        candidatas = por_email.get(p["email"]) or por_nome.get(_normalizar(p["cliente"])) or []
        # Cobrança paga a partir do dia do pedido: ela voltou e comprou.
        if any(c["status"] == "paid" and (c["created_at"] or "")[:10] >= dia for c in candidatas):
            continue
        # Mesma pessoa tentando o mesmo carrinho de novo conta uma vez só.
        chave = (_normalizar(p["cliente"]) or p["email"], p["total"])
        if chave in vistos:
            continue
        vistos.add(chave)
        linhas.append({
            "id": p["id"],
            "criado_em": p["criado_em"],
            "cliente": p["cliente"],
            "email": p["email"],
            "telefone": p["telefone"] or "",
            "itens": p["itens"] or "",
            "valor": p["total"] or 0,
            "numero": p["numero"],
            "cupom": p["cupom"] or "",
            "cidade": p["cidade"] or "",
            "pedidos_anteriores": 0,
            "situacao": "Gerou o pedido e não pagou",
            "situacao_loja": p["situacao"],
        })
    con.close()
    return linhas


def pedido_de_cada_cobranca() -> dict:
    """{id da cobrança: pedido da loja}, para pôr cidade e peças ao lado do
    dinheiro.

    A Pagar.me guarda o valor, não o que foi vendido nem para onde: das
    cobranças pagas, nenhuma tem endereço. O que a cliente levou e a cidade
    só existem na Shopify, então as duas pontas precisam ser amarradas.

    O casamento é por e-mail, com nome normalizado de reserva, dentro de dois
    dias. O valor não serve de filtro duro porque erra dos dois lados: para
    baixo, o total da Shopify é o preço ANTES do desconto do Pix, que o app
    de pagamento aplica por fora (R$ 878 vira R$ 834,10); para cima, no
    cartão parcelado a cobrança carrega os juros repassados (pedido de
    R$ 1.266 virou cobrança de R$ 1.589,72). Então: candidato único dentro da
    janela vence; havendo mais de um, o valor mais próximo decide.
    """
    import nuvem
    con = _conn()
    con.row_factory = sqlite3.Row
    cobrancas = [dict(r) for r in con.execute(
        "SELECT id, customer_name, customer_email, amount, created_at, status FROM charges"
    ).fetchall()]
    con.close()

    vistos, pedidos = set(), []
    for p in list(nuvem.ler_pedidos()) + pedidos_para_nuvem():
        if p["numero"] in vistos:
            continue
        vistos.add(p["numero"])
        pedidos.append(p)

    por_email, por_nome = {}, {}
    for p in pedidos:
        if p.get("email"):
            por_email.setdefault(p["email"].strip().lower(), []).append(p)
        n = _normalizar(p.get("cliente") or "")
        if n:
            por_nome.setdefault(n, []).append(p)

    def dia(iso):
        return (str(iso) or "")[:10]

    # A venda que deu certo escolhe primeiro. Cada pedido só pode pertencer a
    # uma cobrança, e percorrendo por data a tentativa que falhou antes ficava
    # com o pedido, deixando a venda paga sem cidade nem peças: era o caso de
    # 7 das 8 vendas pagas que apareciam em branco.
    ordem = {"paid": 0, "pending": 1, "canceled": 2, "failed": 3}
    saida, usados = {}, set()
    for c in sorted(cobrancas, key=lambda c: (ordem.get(c["status"], 9),
                                              c["created_at"] or "")):
        cand = (por_email.get((c["customer_email"] or "").strip().lower())
                or por_nome.get(_normalizar(c["customer_name"] or "")) or [])
        perto = []
        for p in cand:
            if p["numero"] in usados:
                continue
            try:
                d = abs((date.fromisoformat(dia(p["criado_em"]))
                         - date.fromisoformat(dia(c["created_at"]))).days)
            except Exception:
                continue
            if d > 2:
                continue
            total = p.get("total") or 0
            perto.append((d, abs(total - c["amount"]), p))
        if not perto:
            continue
        perto.sort(key=lambda x: (x[0], x[1]))
        p = perto[0][2]
        usados.add(p["numero"])
        saida[c["id"]] = p

    # Cartão recusado não vira pedido na Shopify, mas o carrinho abandonado
    # daquela tentativa guarda as peças e a cidade. Sem esta reserva a venda
    # recusada aparecia vazia, como se não houvesse dado nenhum, quando o
    # dado estava a uma consulta de distância.
    con = _conn()
    con.row_factory = sqlite3.Row
    carrinhos = [dict(r) for r in con.execute(
        "SELECT criado_em, cliente, email, itens, cidade, uf FROM abandoned_checkouts"
    ).fetchall()]
    con.close()
    car_email, car_nome = {}, {}
    for a in carrinhos:
        if a.get("email"):
            car_email.setdefault(a["email"].strip().lower(), []).append(a)
        n = _normalizar(a.get("cliente") or "")
        if n:
            car_nome.setdefault(n, []).append(a)

    for c in cobrancas:
        if c["id"] in saida:
            continue
        cand = (car_email.get((c["customer_email"] or "").strip().lower())
                or car_nome.get(_normalizar(c["customer_name"] or "")) or [])
        melhor, menor = None, 99
        for a in cand:
            try:
                d = abs((date.fromisoformat(dia(a["criado_em"]))
                         - date.fromisoformat(dia(c["created_at"]))).days)
            except Exception:
                continue
            if d <= 2 and d < menor:
                melhor, menor = a, d
        if melhor:
            # Marcado como carrinho para a tela poder dizer que a compra não
            # se completou, em vez de exibir como se fosse pedido.
            saida[c["id"]] = {"numero": "", "cliente": melhor["cliente"],
                              "cidade": melhor["cidade"], "uf": melhor["uf"],
                              "itens": melhor["itens"], "origem": "carrinho"}
    return saida


def query_charges(
    date_from: str = None,
    date_to: str = None,
    status: str = None,
    payment_method: str = None,
) -> "list[dict]":
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    sql = "SELECT * FROM charges WHERE 1=1"
    params = []
    if date_from:
        sql += " AND created_at >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND created_at < ?"
        params.append(_next_day(date_to))
    if status:
        sql += " AND status = ?"
        params.append(status)
    if payment_method:
        sql += " AND payment_method = ?"
        params.append(payment_method)
    sql += " ORDER BY created_at DESC"
    cur.execute(sql, params)
    rows = [dict(r) for r in cur.fetchall()]
    con.close()
    return rows


def custo_das_vendas(date_from: str = None, date_to: str = None) -> dict:
    """A ponte entre 'quanto vendeu' e 'quanto recebe'.

    Parte dos recebíveis (uma venda parcelada vira N recebíveis) e abre
    bruto → MDR → antecipação → líquido. Filtra pela data da VENDA, não pela
    data de liquidação.

    O corte é feito pelas COBRANÇAS do período, não pela data dos recebíveis:
    amarrando os dois lados pelo charge_id, o bruto da ponte é exatamente o
    total vendido mostrado acima dela. Filtrar cada lado pela sua própria data
    faz os números divergirem (uma venda criada num dia e capturada no
    seguinte cai em janelas diferentes).
    """
    con = _conn()
    cur = con.cursor()
    sql = """
        SELECT COALESCE(SUM(p.amount),0), COALESCE(SUM(p.fee),0),
               COALESCE(SUM(p.anticipation_fee),0), COUNT(*)
          FROM payables p
          JOIN charges c ON c.id = p.charge_id
         WHERE c.status = 'paid'
    """
    params = []
    if date_from:
        sql += " AND c.created_at >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND c.created_at < ?"
        params.append(_next_day(date_to))
    cur.execute(sql, params)
    bruto, mdr, antec, n = cur.fetchone()
    con.close()
    return {
        "bruto": bruto,
        "mdr": mdr,
        "antecipacao": antec,
        "liquido": bruto - mdr - antec,
        "parcelas": n,
        "custo_pct": ((mdr + antec) / bruto * 100) if bruto else 0.0,
    }


def extrato_bancario(recipient_id: str = None) -> "list[dict]":
    """Lançamentos que de fato mexeram no saldo, do mais antigo ao mais novo.

    Só status 'available': os outros são contrapartida contábil (recebível
    futuro, contrapartida de transferência) e não movimentam a conta.

    Traz junto o recebível e a venda de origem quando existem, para o extrato
    poder dizer "liquidação da venda da Fulana" em vez de um id solto. O LEFT
    JOIN falha de propósito em transferências e tarifas, que não têm venda.
    """
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    # Dois caminhos até a venda, porque o lançamento aponta para coisas
    # diferentes conforme o tipo: recebível liquidado normalmente traz o id do
    # próprio recebível; liquidação de antecipação traz um arranjo de
    # liquidação, que é a chave que o recebível também carrega.
    sql = """
        SELECT o.id, o.created_at, o.type, o.amount, o.fee,
               o.amount - o.fee AS valor,
               o.movement_object_id, o.movement_object_type,
               COALESCE(p.type, pa.type)                     AS tipo_recebivel,
               COALESCE(p.payment_method, pa.payment_method)  AS payment_method,
               COALESCE(p.installment, pa.installment)        AS installment,
               COALESCE(c.customer_name, ca.customer_name)    AS customer_name,
               COALESCE(c.amount, ca.amount)                  AS venda_total,
               COALESCE(c.installments, ca.installments)      AS venda_parcelas,
               json_extract(o.raw_json, '$.movement_object.brand')       AS bandeira,
               json_extract(o.raw_json, '$.movement_object.description') AS descricao_tarifa
          FROM balance_operations o
          LEFT JOIN payables p  ON p.id = o.movement_object_id
          LEFT JOIN charges  c  ON c.id = p.charge_id
          -- Um arranjo pode casar com mais de um recebível (o original e sua
          -- reversão). Sem reduzir a um só, o LEFT JOIN duplica o lançamento e
          -- o saldo corrido passa a somar o mesmo valor duas vezes.
          LEFT JOIN (
                SELECT arranjo, MIN(id) AS pid
                  FROM payables
                 WHERE arranjo IS NOT NULL AND amount > 0
                 GROUP BY arranjo
          ) ar ON ar.arranjo = o.arranjo
          LEFT JOIN payables pa ON pa.id = ar.pid
          LEFT JOIN charges  ca ON ca.id = pa.charge_id
         WHERE o.status = 'available'
    """
    params = []
    if recipient_id:
        sql += " AND o.recipient_id = ?"
        params.append(recipient_id)
    sql += " ORDER BY o.created_at, o.id"
    cur.execute(sql, params)
    rows = [dict(r) for r in cur.fetchall()]
    con.close()
    return rows

def faturamento_site_ate_dia(dia: int) -> "dict[str, int]":
    """Faturamento pago do site em cada mês, só do dia 1 ao dia `dia`, em
    centavos e em horário de Brasília, como resumo_mensal. Para comparar o mês
    corrente com os anteriores até o mesmo dia (Pedro, 08/12/2026)."""
    con = _conn()
    cur = con.cursor()
    cur.execute("""
        SELECT strftime('%Y-%m', datetime(created_at, '-3 hours')) AS mes, SUM(amount)
          FROM charges
         WHERE status = 'paid'
           AND CAST(strftime('%d', datetime(created_at, '-3 hours')) AS INTEGER) <= ?
         GROUP BY mes
    """, (int(dia),))
    r = {m: int(v or 0) for m, v in cur.fetchall()}
    con.close()
    return r


def resumo_mensal() -> "list[dict]":
    """Série mensal de todo o histórico, sem recorte de período.

    Duas consultas em vez de um JOIN só: juntar payables a charges multiplica
    as linhas (uma venda parcelada vira N recebíveis) e inflaria a contagem
    de vendas. Cada lado é agregado no seu grão e depois casado por mês.

    O mês sai em horário de Brasília: sem o ajuste, venda feita depois das 21h
    do último dia do mês cairia no mês seguinte.
    """
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    cur.execute("""
        SELECT strftime('%Y-%m', datetime(created_at, '-3 hours')) AS mes,
               SUM(CASE WHEN status = 'paid' THEN amount ELSE 0 END) AS faturamento,
               SUM(CASE WHEN status = 'paid' THEN 1 ELSE 0 END) AS vendas
          FROM charges
         GROUP BY mes
    """)
    meses = {r["mes"]: dict(r) for r in cur.fetchall()}

    cur.execute("""
        SELECT strftime('%Y-%m', datetime(c.created_at, '-3 hours')) AS mes,
               SUM(p.fee) AS mdr,
               SUM(COALESCE(p.anticipation_fee, 0)) AS antecipacao
          FROM payables p
          JOIN charges c ON c.id = p.charge_id
         WHERE c.status = 'paid'
         GROUP BY mes
    """)
    custos = {r["mes"]: dict(r) for r in cur.fetchall()}
    con.close()

    # Aprovação é venda sobre compra tentada, não sobre cobrança: contar
    # cobrança fazia cada retentativa derrubar o mês. Mesmo agrupamento da
    # aba Vendas, pelo mês da tentativa mais recente em horário de Brasília.
    from datetime import timedelta as _td3
    perdidas_mes = {}
    for p in vendas_perdidas():
        quando = _instante(p["created_at"])
        if not quando:
            continue
        mes = (quando - _td3(hours=3)).strftime("%Y-%m")
        perdidas_mes[mes] = perdidas_mes.get(mes, 0) + 1

    linhas = []
    for mes in sorted(meses):
        m = meses[mes]
        c = custos.get(mes, {})
        fat = m["faturamento"] or 0
        mdr = c.get("mdr") or 0
        antec = c.get("antecipacao") or 0
        vendas = m["vendas"] or 0
        perdidas = perdidas_mes.get(mes, 0)
        compras = vendas + perdidas
        linhas.append({
            "mes": mes,
            "faturamento": fat,
            "vendas": vendas,
            "perdidas": perdidas,
            "tentativas": compras,
            "ticket": int(fat / vendas) if vendas else 0,
            "aprovacao": (vendas / compras * 100) if compras else 0,
            "custo": mdr + antec,
            "custo_pct": ((mdr + antec) / fat * 100) if fat else 0,
            "liquido": fat - mdr - antec,
        })
    return linhas


def a_receber_detalhado(recipient_id: str = None) -> "list[dict]":
    """Parcelas a receber com a venda que as originou.

    O recebível sozinho não diz de quem é, o nome do cliente e o valor da
    compra vivem em `charges`, alcançados pelo charge_id. LEFT JOIN porque
    a venda pode ser anterior à janela sincronizada.
    """
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    sql = """
        SELECT p.payment_date, p.created_at, p.payment_method,
               p.amount, p.fee, COALESCE(p.anticipation_fee, 0) AS anticipation_fee,
               p.amount - p.fee - COALESCE(p.anticipation_fee, 0) AS liquido,
               p.installment,
               c.customer_name, c.amount AS venda_total, c.installments AS venda_parcelas
          FROM payables p
          LEFT JOIN charges c ON c.id = p.charge_id
         WHERE p.status = 'waiting_funds'
    """
    params = []
    if recipient_id:
        sql += " AND p.recipient_id = ?"
        params.append(recipient_id)
    sql += " ORDER BY p.payment_date, c.customer_name, p.installment"
    cur.execute(sql, params)
    rows = [dict(r) for r in cur.fetchall()]
    con.close()
    return rows


def custo_por_meio(date_from: str = None, date_to: str = None) -> "list[dict]":
    """Taxa efetivamente paga, por meio de pagamento, no período.

    Mesmo corte por cobrança de custo_das_vendas, para os números baterem.
    """
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    sql = """
        SELECT p.payment_method AS meio,
               SUM(p.amount) AS bruto,
               SUM(p.fee) AS mdr,
               SUM(COALESCE(p.anticipation_fee, 0)) AS antec,
               COUNT(*) AS parcelas
          FROM payables p
          JOIN charges c ON c.id = p.charge_id
         WHERE c.status = 'paid'
    """
    params = []
    if date_from:
        sql += " AND c.created_at >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND c.created_at < ?"
        params.append(_next_day(date_to))
    sql += " GROUP BY p.payment_method HAVING bruto > 0 ORDER BY bruto DESC"
    cur.execute(sql, params)
    linhas = []
    for r in cur.fetchall():
        d = dict(r)
        d["mdr_pct"] = d["mdr"] / d["bruto"] * 100
        d["antec_pct"] = d["antec"] / d["bruto"] * 100
        d["total_pct"] = (d["mdr"] + d["antec"]) / d["bruto"] * 100
        linhas.append(d)
    con.close()
    return linhas


def agenda_recebimentos(recipient_id: str = None) -> "list[dict]":
    """Quando cada valor cai na conta, agrupado por data de liquidação.

    Inclui 'prepaid' porque os estornos de antecipação dão baixa nos
    recebíveis já antecipados que ainda constam como pendentes.
    """
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    sql = """
        SELECT substr(payment_date, 1, 10) AS dia,
               SUM(amount - fee - COALESCE(anticipation_fee, 0)) AS liquido,
               COUNT(*) AS parcelas
          FROM payables
         WHERE status IN ('waiting_funds', 'prepaid')
    """
    params = []
    if recipient_id:
        sql += " AND recipient_id = ?"
        params.append(recipient_id)
    sql += " GROUP BY dia HAVING liquido != 0 ORDER BY dia"
    cur.execute(sql, params)
    rows = [dict(r) for r in cur.fetchall()]
    con.close()
    return rows


def _log_sync(table_name: str, count: int):
    con = _conn()
    con.execute(
        "INSERT INTO sync_log (table_name, records_upserted) VALUES (?, ?)",
        (table_name, count),
    )
    con.commit()
    con.close()


def query_balance_operations(
    date_from: str = None,
    date_to: str = None,
    status: str = None,
    type_filter: str = None,
    recipient_id: str = None,
) -> "list[dict]":
    import json
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    sql = "SELECT * FROM balance_operations WHERE 1=1"
    params = []
    if date_from:
        sql += " AND created_at >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND created_at < ?"
        params.append(_next_day(date_to))
    if status:
        sql += " AND status = ?"
        params.append(status)
    if type_filter:
        sql += " AND type = ?"
        params.append(type_filter)
    if recipient_id:
        sql += " AND recipient_id = ?"
        params.append(recipient_id)
    sql += " ORDER BY created_at DESC"
    cur.execute(sql, params)
    rows = [dict(r) for r in cur.fetchall()]
    con.close()
    return rows


def query_payables(
    date_from: str = None,
    date_to: str = None,
    payment_date_from: str = None,
    payment_date_to: str = None,
    status: str = None,
    type_filter: str = None,
    recipient_id: str = None,
) -> "list[dict]":
    import json
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    sql = "SELECT * FROM payables WHERE 1=1"
    params = []
    if date_from:
        sql += " AND created_at >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND created_at < ?"
        params.append(_next_day(date_to))
    if payment_date_from:
        sql += " AND payment_date >= ?"
        params.append(payment_date_from)
    if payment_date_to:
        sql += " AND payment_date < ?"
        params.append(_next_day(payment_date_to))
    if status:
        sql += " AND status = ?"
        params.append(status)
    if type_filter:
        sql += " AND type = ?"
        params.append(type_filter)
    if recipient_id:
        sql += " AND recipient_id = ?"
        params.append(recipient_id)
    sql += " ORDER BY payment_date DESC, created_at DESC"
    cur.execute(sql, params)
    rows = [dict(r) for r in cur.fetchall()]
    con.close()
    return rows


def compute_a_receber(recipient_id: str = None) -> dict:
    """Reproduz o card 'A receber' do Dash a partir dos dados locais.

    Três componentes, todos fora de qualquer filtro de período (o saldo futuro
    do portal é total, não recortado por data):
      1. recebíveis pendentes, líquidos de taxa E de taxa de antecipação;
      2. estornos de antecipação (status 'prepaid'), que dão baixa nos
         recebíveis já antecipados mas ainda marcados como pendentes;
      3. tarifas lançadas e ainda não cobradas (fee_collection pendente).
    """
    con = _conn()
    cur = con.cursor()

    where_recip = " AND recipient_id = ?" if recipient_id else ""
    args = [recipient_id] if recipient_id else []

    cur.execute(
        "SELECT COALESCE(SUM(amount - fee - COALESCE(anticipation_fee, 0)), 0) "
        "FROM payables WHERE status = 'waiting_funds'" + where_recip, args)
    pendentes = cur.fetchone()[0]

    cur.execute(
        "SELECT COALESCE(SUM(amount - fee - COALESCE(anticipation_fee, 0)), 0) "
        "FROM payables WHERE status = 'prepaid'" + where_recip, args)
    antecipados = cur.fetchone()[0]

    cur.execute(
        "SELECT COALESCE(SUM(amount - fee), 0) FROM balance_operations "
        "WHERE status = 'waiting_funds' AND type = 'fee_collection'" + where_recip, args)
    tarifas = cur.fetchone()[0]

    con.close()
    return {
        "pendentes": pendentes,
        "antecipados": antecipados,
        "tarifas": tarifas,
        "total": pendentes + antecipados + tarifas,
    }


def get_oldest_waiting_payable_date() -> "str | None":
    """Data de criação do recebível pendente mais antigo (para refresh de status)."""
    con = _conn()
    cur = con.cursor()
    cur.execute("SELECT MIN(created_at) FROM payables WHERE status = 'waiting_funds'")
    row = cur.fetchone()
    con.close()
    return row[0] if row and row[0] else None


def get_db_counts() -> dict:
    con = _conn()
    cur = con.cursor()
    cur.execute("SELECT COUNT(*) FROM balance_operations")
    ops = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM payables")
    pay = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM charges")
    chg = cur.fetchone()[0]
    cur.execute(
        "SELECT synced_at, table_name, records_upserted FROM sync_log ORDER BY synced_at DESC LIMIT 5"
    )
    logs = cur.fetchall()
    con.close()
    return {"balance_operations": ops, "payables": pay, "charges": chg, "recent_sync": logs}


def ultima_sincronizacao() -> str:
    """Quando os dados foram baixados pela última vez, em UTC. '' se nunca."""
    con = _conn()
    r = con.execute("SELECT MAX(synced_at) FROM sync_log").fetchone()
    con.close()
    return (r[0] or "") if r else ""


def horas_desde_sincronizacao():
    """Idade dos dados em horas. None se nunca sincronizou."""
    from datetime import datetime, timezone
    quando = ultima_sincronizacao()
    if not quando:
        return None
    try:
        t = datetime.fromisoformat(quando).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - t).total_seconds() / 3600


# Tentativa repetida não é venda perdida a mais, e quem tentou de novo e
# conseguiu não é venda perdida nenhuma.
_HORAS_MESMA_TENTATIVA = 24     # intervalo máximo entre tentativas da mesma compra
_DIAS_PARA_CONVERTER = 7        # prazo em que pagar depois ainda conta como a mesma compra
_DIAS_PARA_PAGAR_POR_FORA = 30  # prazo para a mesma compra reaparecer como link ou Pix na conta
_PARTICULAS = {"de", "da", "do", "dos", "das", "e"}


def _nome_em_pedacos(nome: str) -> set:
    """Pedaços comparáveis de um nome, sem partícula e sem apelido curto."""
    return {p for p in _normalizar(nome).split() if len(p) >= 3 and p not in _PARTICULAS}


def _pagou_fora_da_pagarme() -> list:
    """Quem pagou por link ou Pix direto na conta, com data e nome em pedaços.

    A Pagar.me não sabe de nada que não passou por ela. A Fabiana Sarkis
    gerou um Pix de R$ 898,70 em 12/09/2026 que a Shopify deu como expirado
    e a Pagar.me como pendente, e pagou por link no dia 30/09: o dinheiro
    está no extrato e no caixa, mas a venda continuava na lista de perdidas.
    O Pedro mandou ajustar em 02/10/2026.

    Falha para o lado seguro: se o extrato não estiver disponível, a lista
    de perdidas fica como era antes.
    """
    try:
        import extrato
        e = extrato.carregar()
    except Exception:
        return []
    try:
        entradas = e[(e.sentido == "entrada") & (e.natureza == "venda_fisica")
                     & (e.categoria.isin(["Link de pagamento", "Pix direto"]))]
        return [(q.to_pydatetime() if hasattr(q, "to_pydatetime") else q,
                 _nome_em_pedacos(str(n)), int(round(float(v) * 100)))
                for q, n, v in zip(entradas.data, entradas.contraparte, entradas.valor)]
    except Exception:
        return []


def _instante(texto: str):
    """'2026-09-06T12:45:00Z' em datetime, ou None. Só para medir distância
    entre tentativas, por isso não precisa de fuso: todas vêm em UTC."""
    if not texto:
        return None
    from datetime import datetime
    try:
        return datetime.strptime(texto[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def vendas_perdidas(date_from: str = None, date_to: str = None) -> "list[dict]":
    """Compras que a pessoa tentou fazer e não entraram, uma por pessoa.

    Contar cobrança não paga é contar errado duas vezes. A Ji Park gerou
    quatro Pix de R$ 425,60 no intervalo de um minuto em 06/09/2026: é uma
    compra perdida, não quatro. E a Leticia Blazzi falhou duas vezes e pagou
    na terceira, um minuto depois: não perdeu nada, e mesmo assim entrava na
    lista com as duas falhas. Em setembro isso inflava a perda de
    R$ 2.202,30 para R$ 5.263,50, e derrubava a aprovação de 88% para 70%.

    A regra: tentativas da mesma pessoa pelo mesmo valor a menos de 24 horas
    de distância são uma compra só. A compra sai da lista se a pessoa pagou
    qualquer coisa nos 7 dias seguintes à primeira tentativa, por qualquer
    valor, porque a segunda tentativa costuma vir com desconto de Pix e o
    valor muda.

    Devolve a tentativa mais recente de cada compra, com quantas foram.
    """
    from datetime import timedelta as _td
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    cur.execute("SELECT * FROM charges ORDER BY created_at")
    todas = [dict(r) for r in cur.fetchall()]
    con.close()

    pagamentos = {}
    for c in todas:
        if c["status"] != "paid":
            continue
        quando = _instante(c["created_at"])
        if not quando:
            continue
        for chave in (c["customer_email"] or "", _normalizar(c["customer_name"])):
            if chave:
                pagamentos.setdefault(chave, []).append(quando)

    def quem(c):
        return c["customer_email"] or _normalizar(c["customer_name"]) or c["id"]

    # Agrupa tentativas em compras. Sequência já vem ordenada por data, então
    # basta olhar a distância para a tentativa anterior da mesma chave.
    compras, aberta = [], {}
    for c in todas:
        if c["status"] == "paid":
            continue
        chave = (quem(c), c["amount"])
        quando = _instante(c["created_at"])
        g = aberta.get(chave)
        if g and quando and g["ate"] and (quando - g["ate"]) <= _td(hours=_HORAS_MESMA_TENTATIVA):
            g["tentativas"] += 1
            g["ate"] = quando
            g["ultima"] = c
            continue
        g = {"tentativas": 1, "de": quando, "ate": quando, "primeira": c, "ultima": c}
        aberta[chave] = g
        compras.append(g)

    fora = _pagou_fora_da_pagarme()
    saida = []
    for g in compras:
        c, inicio = g["ultima"], g["de"]
        # Pagou nos dias seguintes? Então a compra aconteceu, não é perda.
        if inicio and any(
            inicio <= q <= inicio + _td(days=_DIAS_PARA_CONVERTER)
            for chave in (c["customer_email"] or "", _normalizar(c["customer_name"]))
            for q in pagamentos.get(chave, [])
        ):
            continue
        # Ou pagou por fora da Pagar.me, por link ou Pix na conta. Aqui a
        # identidade é nome mais valor exato, não proximidade de data: a
        # cobrança abandonada vira link que a Ana manda dias depois, e no
        # caso da Fabiana foram 18 dias entre uma coisa e outra. Dois
        # pedaços do nome porque o extrato traz o nome completo do titular
        # e a cobrança costuma trazer só parte dele.
        pedacos = _nome_em_pedacos(c["customer_name"])
        if inicio and len(pedacos) >= 2 and any(
            valor == c["amount"]
            and inicio <= q <= inicio + _td(days=_DIAS_PARA_PAGAR_POR_FORA)
            and len(pedacos & outros) >= 2
            for q, outros, valor in fora
        ):
            continue
        # O período recorta pela tentativa mais recente, que é a que a tabela
        # mostra: assim o que aparece na lista está sempre dentro da janela.
        dia = (c["created_at"] or "")[:10]
        if (date_from and dia < date_from) or (date_to and dia > date_to):
            continue
        saida.append({**c, "tentativas": g["tentativas"],
                      "primeira_em": g["primeira"]["created_at"]})
    saida.sort(key=lambda r: r["created_at"] or "", reverse=True)
    return saida


def recebimento_atrasado() -> "list[dict]":
    """Por mês de venda, quanto do líquido só caiu no mês seguinte.

    Serve para medir o prazo de recebimento em vez de arbitrá-lo: com
    antecipação automática quase tudo liquida em sete dias, e só a última
    semana do mês atravessa.
    """
    con = _conn()
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    cur.execute("""
        SELECT strftime('%Y-%m', datetime(c.created_at, '-3 hours')) AS mes,
               SUM(p.amount - p.fee - COALESCE(p.anticipation_fee, 0)) / 100.0 AS liquido,
               SUM(CASE WHEN strftime('%Y-%m', datetime(p.payment_date, '-3 hours'))
                         > strftime('%Y-%m', datetime(c.created_at, '-3 hours'))
                   THEN p.amount - p.fee - COALESCE(p.anticipation_fee, 0) ELSE 0 END) / 100.0
                 AS cai_depois
          FROM payables p JOIN charges c ON c.id = p.charge_id
         WHERE c.status = 'paid'
         GROUP BY mes ORDER BY mes
    """)
    linhas = [dict(r) for r in cur.fetchall()]
    con.close()
    return linhas
