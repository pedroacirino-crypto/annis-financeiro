"""Estande da Annis no Mercado do Bem, 12 e 13/12/2026 (Pedro, 04/12).

O iPad do estande fica em annis.store/pages/evento e grava em
campanha.evento_cadastros (campanha/evento.sql). Este script pega o que
chegou e, para cada cadastro:

  visita  o e-mail de boas-vindas com o cashback: 10% da primeira compra no site até
          PRAZO (15/01) voltam em cashback (quem gera é o campanha/cashback.py,
          origem "evento").
  compra  o mesmo, mais um cupom só dela: 10% numa compra no site, peças fora
          da sale, vale até PRAZO (15/01). Código 001MARIA.S (contador, nome e inicial do sobrenome), gerado no banco e mostrado na tela. Não soma com o FRETEGRATIS
          (ele não combina com desconto de peça, para não dar frete grátis na sale; Pedro, 04/12).

Por que o visitante ganha cashback e não desconto (Pedro, 04/12): quem
comprou no estande não pode pagar mais caro que quem só passou por lá.

O e-mail leva a arte do evento, 4 peças do lançamento e 4 da sale (como o d4)
e o link de sair. Só sai com evento.aprovado: true em textos.yaml; antes
disso os cadastros esperam na fila.

    python campanha/evento.py              processa a fila (evento.yml, a cada 2 min no fim de semana)
    python campanha/evento.py --simular
    python campanha/evento.py previa       manda as duas versões para contato@annis.store
    python campanha/evento.py status
"""

import os
import re
import secrets
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import nuvem  # noqa: E402
import shopify_client  # noqa: E402
from avisos import gmail  # noqa: E402
from avisos.regua import blocos as B  # noqa: E402
from avisos.regua import modelos, motor  # noqa: E402
from campanha import cashback as CB  # noqa: E402
from campanha import cashback_emails as CE  # noqa: E402
from campanha import divulgacao as DV  # noqa: E402
from sqlalchemy import text  # noqa: E402

EVENTO = "mercado-do-bem-2026-12"
TAG = "evento-sp-2026-12"
BRT = timezone(timedelta(hours=-3))
# Uma data só para as duas regras (Pedro, 04/12): o cupom de quem comprou vale até 15/01 e
# a primeira compra no site de quem visitou precisa sair até 15/01 para gerar o cashback.
PRAZO = datetime(2027, 1, 15, 23, 59, 59, tzinfo=BRT)
DESCONTO = 0.10
REMETENTE = DV.REMETENTE
CONTATO = DV.CONTATO


def _g(q, v=None):
    return shopify_client._graphql(q, v or {})


def _erros(r, chave):
    if r[chave].get("userErrors"):
        raise RuntimeError(f"Shopify {chave}: {r[chave]['userErrors']}")
    return r[chave]


# Peças do e-mail ---------------------------------------------------------------

_NOVAS = """query{products(first:40, sortKey:CREATED_AT, reverse:true, query:"status:active"){nodes{title handle productType
  collections(first:10){nodes{handle}} featuredMedia{preview{image{url}}}
  variants(first:20){nodes{price compareAtPrice availableForSale}}}}}"""


def novas(n: int = 4) -> list:
    """As peças mais novas do site, à venda e fora da sale, sem acessórios."""
    saida = []
    for p in _g(_NOVAS)["products"]["nodes"]:
        cols = {c["handle"] for c in p["collections"]["nodes"]}
        vs = [v for v in p["variants"]["nodes"] if v["availableForSale"]]
        if not vs or not p["featuredMedia"] or "acessorios" in cols or "sale" in cols:
            continue
        saida.append({"nome": p["title"], "url": f"https://annis.store/products/{p['handle']}",
                      "img": p["featuredMedia"]["preview"]["image"]["url"].split("?")[0] + "?width=560",
                      "por": min(float(v["price"]) for v in vs)})
        if len(saida) == n:
            break
    return saida


def pecas() -> dict:
    return {"novas": novas(4), "sale": DV.sale_ao_vivo(4, "sale")}


# Montagem ----------------------------------------------------------------------

def _cartao_preco(x: dict) -> str:
    return f"""<td width="50%" valign="top" style="width:50%;padding:0 6px 22px 6px;">
<a href="{x['url']}" style="text-decoration:none;color:{B.TINTA};"><img src="{x['img']}" width="248" alt="{B.esc(x['nome'])}" style="width:100%;height:auto;display:block;background:#efe3d6;">
<p style="margin:10px 0 0 0;font-family:{B.SERIF};font-size:17px;line-height:1.25;color:{B.TINTA};">{B.esc(x['nome'])}</p>
<p style="margin:4px 0 0 0;font-size:13px;color:{B.TINTA};">{DV._reais(x['por'])}</p></a></td>"""


def _grade_novas(rotulo: str, itens: list) -> str:
    linhas = "".join("<tr>" + "".join(_cartao_preco(x) for x in itens[i:i + 2]) + "</tr>" for i in range(0, len(itens), 2))
    return (f'<tr><td class="px" style="padding:10px 38px 6px 38px;"><div style="padding:0 6px;">{B._eyebrow(rotulo)}</div>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{linhas}</table></td></tr>')


def _oferta(grande: str, pequeno: str) -> str:
    return B._sec(f'<p style="margin:0;font-family:{B.SERIF};font-weight:300;font-size:54px;line-height:1;color:{B.MARROM};">{B.esc(grande)}</p>'
                  f'<p style="margin:6px 0 0 0;font-size:13px;color:{B.MARROM};">{B.esc(pequeno)}</p>',
                  topo=6, base=14, alinhar="center")


def montar(tipo: str, v: dict, itens: dict) -> dict:
    """tipo: compra ou visita. v: nome, email, codigo, validade, prazo."""
    T = modelos.textos()
    g, d = T["geral"], T["evento"]
    t = modelos._preencher(d[tipo], v)
    linhas = [B.faixa(d["faixa"]), B.cabecalho(),
              DV._foto_abertura(d["abertura"]),
              B.texto(t["texto"], t["eyebrow"], t["titulo"])]
    if tipo == "compra":
        linhas.append(CE._codigo(t["rotulo_codigo"], v["codigo"]))
    else:
        linhas.append(_oferta(*t["oferta"]))
    linhas.append(CE._regras(t["rotulo_regras"], t["regras"]))
    linhas.append(B.botao(t["botao"], "https://annis.store"))
    if itens.get("novas"):
        linhas.append(_grade_novas(d["rotulo_novas"], itens["novas"]))
        linhas.append(B.botao(d["botao_novas"], d["link_novas"]))
    if itens.get("sale"):
        linhas.append(DV._grade(d["rotulo_sale"], itens["sale"], "", ""))
        linhas.append(B.botao(d["botao_sale"], d["link_sale"]))
    links = [(a, b.replace("{whatsapp}", B.link_whatsapp(g["whatsapp"], "Oi, conheci a Annis no Mercado do Bem")))
             for a, b in g["rodape_links"]]
    rodape = B.rodape(g["rodape"], links, g["empresa"])
    rodape = rodape.replace("</td></tr>", f'<p style="margin:14px 0 0 0;"><a href="{{SAIR}}" style="color:{B.APOIO};font-size:11px;">'
                                          f'{B.esc(d["sair"])}</a></p>{{PIXEL}}</td></tr>', 1)
    linhas.append(rodape)
    marca = f"utm_source=email&amp;utm_medium=email&amp;utm_campaign={EVENTO}&amp;utm_content={tipo}"
    html = re.sub(r'href="(https://annis\.store[^"]*)"',
                  lambda m: f'href="{m[1]}{"&amp;" if "?" in m[1] else "?"}{marca}"', B.documento(t["assunto"], t["previa"], linhas))
    return {"assunto": t["assunto"], "html": html, "texto": modelos._texto_plano(html, t["previa"])}


# Shopify -------------------------------------------------------------------------

def cliente(nome: str, email: str, telefone: str) -> str:
    """Cliente na Shopify com a etiqueta do evento. Quem já existe ganha só a
    etiqueta (nome e preferência de e-mail dela ficam como estão)."""
    achou = _g('query($q:String!){customers(first:1, query:$q){nodes{id email}}}', {"q": f"email:{email}"})["customers"]["nodes"]
    if achou and (achou[0]["email"] or "").lower() == email:
        _erros(_g('mutation($id:ID!,$t:[String!]!){tagsAdd(id:$id, tags:$t){userErrors{message}}}',
                  {"id": achou[0]["id"], "t": [TAG]}), "tagsAdd")
        return achou[0]["id"]
    partes = nome.split(" ", 1)
    entrada = {"firstName": partes[0].title(), "lastName": partes[1].title() if len(partes) > 1 else "",
               "email": email, "phone": f"+55{telefone}", "tags": [TAG],
               "emailMarketingConsent": {"marketingState": "SUBSCRIBED", "marketingOptInLevel": "SINGLE_OPT_IN"}}
    for tentativa in range(2):
        r = _g('mutation($c:CustomerInput!){customerCreate(input:$c){customer{id} userErrors{field message}}}', {"c": entrada})["customerCreate"]
        if not r["userErrors"]:
            return r["customer"]["id"]
        # Celular já usado por outra cliente na Shopify: cria sem ele (o número fica no banco).
        if tentativa == 0 and any("phone" in (e.get("field") or []) for e in r["userErrors"]):
            entrada.pop("phone")
            continue
        raise RuntimeError(f"Shopify customerCreate: {r['userErrors']}")


def cupom(nome: str, codigo: str = None) -> tuple:
    """Cupom de 10% numa compra, peças fora da sale, até PRAZO. O código vem do banco
    (já mostrado na tela); sem ele, gera um no mesmo formato."""
    with nuvem._conectar().connect() as con:
        n = con.execute(text("select count(*) from campanha.evento_cadastros where codigo is not null")).scalar() + 1
    colecao = CB._colecao_fora()
    agora = datetime.now(timezone.utc)
    fixo = codigo
    for _ in range(5):
        codigo = fixo or f"{n:03d}{CB._primeiro_nome(nome)}"
        r = _g('''mutation($d:DiscountCodeBasicInput!){discountCodeBasicCreate(basicCodeDiscount:$d){
            codeDiscountNode{id} userErrors{field message}}}''', {"d": {
            "title": f"Mercado do Bem {nome}"[:80], "code": codigo,
            "startsAt": agora.isoformat(), "endsAt": PRAZO.isoformat(),
            "customerSelection": {"all": True}, "usageLimit": 1, "appliesOncePerCustomer": True,
            "customerGets": {"value": {"percentage": DESCONTO}, "items": {"collections": {"add": [colecao]}}},
            "combinesWith": {"productDiscounts": True, "orderDiscounts": False, "shippingDiscounts": True}}})["discountCodeBasicCreate"]
        if not r["userErrors"]:
            return codigo, r["codeDiscountNode"]["id"], PRAZO
        if fixo or not any(k in str(r["userErrors"]).lower() for k in ("unique", "already", "taken")):
            raise RuntimeError(f"Shopify discountCodeBasicCreate: {r['userErrors']}")
        n += 1
    raise RuntimeError(f"não consegui um código livre para {nome}")


# Fila ----------------------------------------------------------------------------

TESTE = "@annis.store"  # cadastro de teste (contato+qualquer@annis.store): sai mesmo sem aprovação e não vira cliente


def _pegar(so_teste: bool = False) -> list:
    """Reserva os cadastros pendentes (duas execuções juntas não pegam o mesmo)."""
    filtro = f" and email like '%{TESTE}'" if so_teste else ""
    with nuvem._conectar().begin() as con:
        return [dict(r) for r in con.execute(text(
            "update campanha.evento_cadastros set processando = now()"
            " where id in (select id from campanha.evento_cadastros where processado_em is null"
            "   and (processando is null or processando < now() - interval '10 minutes')"
            f"   and coalesce(erro, '') not like 'x3%'{filtro} order by id for update skip locked limit 30)"
            " returning *")).mappings()]


def _primeiro(nome: str) -> str:
    return nome.strip().split(" ")[0].title()


def processar(simular: bool = False) -> None:
    aprovado = modelos.textos()["evento"].get("aprovado")
    if not aprovado and not simular:
        print("e-mail do evento sem aprovação: só os cadastros de teste saem")
    fila = _pegar(so_teste=not aprovado) if not simular else _pendentes()
    if not fila:
        print("nada na fila")
        return
    itens = pecas()
    feitos, erros = [], []
    for c in fila:
        try:
            v = {"nome": _primeiro(c["nome"]), "email": c["email"], "codigo": "", "validade": "",
                 "prazo": PRAZO.strftime("%d/%m")}
            print(f"{c['id']} {c['tipo']}: {v['nome']}")
            if simular:
                continue
            # Tudo fica por fora da Shopify (Pedro, 04/12): o cadastro não vira cliente lá;
            # nome, e-mail e celular ficam em campanha.evento_cadastros e entram nas listas de
            # e-mail depois, a partir do banco. cliente() fica aqui caso isso mude.
            cid = c["cliente_id"] or "banco"
            codigo, desc_id, vence = c["codigo"], c["desconto_id"], None
            if c["tipo"] == "compra" and not desc_id:
                # O código já nasce no banco e aparece na tela do iPad (001PEDRO.C); aqui ele vira cupom na Shopify.
                codigo, desc_id, vence = cupom(c["nome"], codigo)
            with nuvem._conectar().begin() as con:
                con.execute(text("update campanha.evento_cadastros set cliente_id = :cl, codigo = :c, desconto_id = :d where id = :id"),
                            {"cl": cid, "c": codigo, "d": desc_id, "id": c["id"]})
            if codigo:
                v["codigo"] = codigo
                v["validade"] = PRAZO.strftime("%d/%m")
            m = montar(c["tipo"], v, itens)
            token = secrets.token_urlsafe(9)
            with nuvem._conectar().begin() as con:
                con.execute(text("insert into campanha.divulgacao_envios (token, email, nome, grupo, qual)"
                                 " values (:t, :e, :n, 'evento', :q)"),
                            {"t": token, "e": c["email"], "n": v["nome"], "q": f"evento-{c['tipo']}"})
                html, texto = motor.com_cliques(con, m["html"], m["texto"], f"div:{token}", f"evento-{c['tipo']}", "no_ar", False)
                html, texto = DV._finalizar(html, texto, token)
                cab = {"List-Unsubscribe": f"<{DV.SAIR}{token}>, <mailto:{CONTATO}?subject=sair>"}
                mid = gmail.enviar(c["email"], m["assunto"], html, texto, cabecalhos=cab, remetente=REMETENTE)
                con.execute(text("update campanha.divulgacao_envios set message_id = :m where token = :t"), {"m": mid, "t": token})
                con.execute(text("update campanha.evento_cadastros set processado_em = now(), erro = null where id = :id"), {"id": c["id"]})
            feitos.append(f"{v['nome']} ({'cupom ' + codigo if codigo else 'cashback'})")
        except Exception as e:
            vezes = int((c.get("erro") or "x0")[1]) + 1 if (c.get("erro") or "").startswith("x") else 1
            msg = f"x{vezes} {type(e).__name__}: {e}"[:300]
            erros.append(f"{_primeiro(c['nome'])}: {msg}")
            with nuvem._conectar().begin() as con:
                con.execute(text("update campanha.evento_cadastros set erro = :e, processando = null where id = :id"),
                            {"e": msg, "id": c["id"]})
    if feitos or erros:
        aviso = f"Mercado do Bem: {len(feitos)} e-mail(s) enviado(s): " + ", ".join(feitos) if feitos else "Mercado do Bem:"
        if erros:
            aviso += f"\n{len(erros)} com erro (tenta de novo até 3 vezes): " + "; ".join(erros)
        DV._telegram(aviso)


def _pendentes() -> list:
    with nuvem._conectar().connect() as con:
        return [dict(r) for r in con.execute(text(
            "select * from campanha.evento_cadastros where processado_em is null order by id")).mappings()]


def previa() -> None:
    itens = pecas()
    for tipo, v in (("compra", {"nome": "Michelle", "email": "michelle@exemplo.com", "codigo": "001MICHELLE.S",
                                "validade": PRAZO.strftime("%d/%m"), "prazo": PRAZO.strftime("%d/%m")}),
                    ("visita", {"nome": "Michelle", "email": "michelle@exemplo.com", "codigo": "", "validade": "",
                                "prazo": PRAZO.strftime("%d/%m")})):
        m = montar(tipo, v, itens)
        html, texto = DV._finalizar(m["html"], m["texto"], "previa")
        gmail.enviar(CONTATO, f"[prévia evento {tipo}] {m['assunto']}", html, texto, remetente=REMETENTE)
        print(f"{tipo}: {m['assunto']}")


def status() -> None:
    with nuvem._conectar().connect() as con:
        for r in con.execute(text("select tipo, count(*), count(processado_em), count(erro) from campanha.evento_cadastros"
                                  " group by tipo order by tipo")):
            print(f"{r[0]}: {r[1]} cadastros, {r[2]} e-mails enviados, {r[3]} com erro")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "previa":
        previa()
    elif args and args[0] == "status":
        status()
    else:
        processar("--simular" in args)
