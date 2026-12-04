"""E-mails de divulgação do Novembro Annis, 30/10/2026.

Régua (Pedro, 30/10), para quem já comprou e para quem tem cadastro sem compra:

  d1   dom 01/11 10h   todo mundo
  d2   qua 04/11 19h   quem recebeu o d1, não clicou e não comprou:
                       d2a para quem não abriu (reenvio com outro assunto),
                       d2b para quem abriu e não clicou (os tamanhos que restam)
  d3   sex 13/11 10h   quem não comprou, junto do lançamento (data a confirmar)
  d4   qui 26/11 19h   quem não comprou, semana da Black Friday

"Comprou" é qualquer pedido no site a partir de 01/11 com o mesmo e-mail; quem
compra sai da fila. Quem clicou em "Não quero mais receber" (ou cancelou o
marketing na Shopify) sai de tudo. Abertura vem do pixel (campanha/divulgacao.sql);
o Mail do iPhone abre tudo sozinho, então "abriu" de iPhone não quer dizer que leu.

Textos em avisos/regua/textos.yaml (seção divulgacao). Cada e-mail só sai com
"aprovado: true" e dentro da sua janela de datas; nunca duas vezes para a mesma
pessoa (avisos.enviados, "div:<qual>:<email>").

    python campanha/divulgacao.py previa          manda todos para contato@annis.store
    python campanha/divulgacao.py previa d1       só o d1 (o pg_cron manda às 8h de 01/11, com o site já virado)
    python campanha/divulgacao.py enviar d1       manda (o pg_cron chama pelo divulgacao.yml)
    python campanha/divulgacao.py enviar d1 --simular
    python campanha/divulgacao.py status          enviados, aberturas, cliques e compras
"""

import email
import imaplib
import os
import re
import secrets
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import nuvem  # noqa: E402
import shopify_client  # noqa: E402
from avisos import gmail  # noqa: E402
from avisos.regua import blocos as B  # noqa: E402
from avisos.regua import modelos, motor  # noqa: E402
from sqlalchemy import text  # noqa: E402

CONTATO = "contato@annis.store"
# Apelido da contato@ só para divulgação (Pedro, 30/10); respostas caem na contato@.
REMETENTE = "Annis <novidades@annis.store>"
BRT = timezone(timedelta(hours=-3))
INICIO = datetime(2026, 11, 1, 0, 0, tzinfo=BRT)
PIXEL = ("https://mkgrmljousyvggpxmofj.supabase.co/rest/v1/rpc/abriu"
         "?apikey=sb_publishable_KMXewGoRe3rCgXEhknGzdQ_pP09F1YW&p=")
SAIR = "https://annis.store/pages/sair?p="
PAUSA = 2  # segundos entre um e-mail e outro
NAO_MANDAR = {"contato@annis.store", "pedidos@annis.store", "novidades@annis.store"}

# Janela em que cada e-mail pode sair (Brasília); fora dela o script recusa.
JANELA = {
    "d1": (datetime(2026, 11, 1, 0, 0, tzinfo=BRT), datetime(2026, 11, 3, 0, 0, tzinfo=BRT)),
    "d2": (datetime(2026, 11, 3, 0, 0, tzinfo=BRT), datetime(2026, 11, 7, 0, 0, tzinfo=BRT)),
    "d3": (datetime(2026, 11, 9, 0, 0, tzinfo=BRT), datetime(2026, 11, 21, 0, 0, tzinfo=BRT)),
    "d4": (datetime(2026, 11, 24, 0, 0, tzinfo=BRT), datetime(2026, 12, 1, 0, 0, tzinfo=BRT)),
    "d5": (datetime(2026, 11, 29, 0, 0, tzinfo=BRT), datetime(2026, 11, 30, 0, 0, tzinfo=BRT)),
}
# Últimas horas (d5, 29/11): quem comprou depois do d4 não recebe de novo.
D4_SAIU = datetime(2026, 11, 27, 13, 59, tzinfo=BRT)
# Os que mostram os tamanhos que restam de cada peça.
COM_TAMANHOS = ("d2a", "d2b")


def _g(q, v=None):
    return shopify_client._graphql(q, v or {})


# Quem recebe -------------------------------------------------------------------

_CLIENTES = """query($c:String){customers(first:250, after:$c){pageInfo{hasNextPage endCursor}
  nodes{firstName numberOfOrders defaultEmailAddress{emailAddress marketingState}}}}"""


def lista() -> list:
    """Todo cadastro com e-mail, menos quem saiu. grupo: cliente (já comprou) ou cadastro."""
    saida, c = {}, None
    while True:
        d = _g(_CLIENTES, {"c": c})["customers"]
        for x in d["nodes"]:
            e = x["defaultEmailAddress"]
            if not e or not e["emailAddress"]:
                continue
            email = e["emailAddress"].strip().lower()
            if email in NAO_MANDAR or e["marketingState"] in ("UNSUBSCRIBED", "REDACTED", "INVALID"):
                continue
            grupo = "cliente" if int(x["numberOfOrders"] or 0) > 0 else "cadastro"
            if email not in saida or grupo == "cliente":
                saida[email] = {"email": email, "nome": (x["firstName"] or "").strip().split(" ")[0].title(), "grupo": grupo}
        if not d["pageInfo"]["hasNextPage"]:
            break
        c = d["pageInfo"]["endCursor"]
    with nuvem._conectar().connect() as con:
        fora = set(con.execute(text("select email from campanha.descadastro")).scalars())
    return [p for e, p in saida.items() if e not in fora]


def sairam_por_email() -> list:
    """Quem pediu para sair pelo botão do Mail ou do Gmail: ele manda um e-mail de
    assunto "sair" para a contato@ (List-Unsubscribe). Às vezes cai no spam, então
    lê a caixa geral e o spam. Devolve quem entrou agora em campanha.descadastro."""
    caixa = imaplib.IMAP4_SSL("imap.gmail.com")
    caixa.login(gmail.CONTA, os.environ["GMAIL_SENHA_APP"].replace(" ", ""))
    pediram = set()
    for linha in caixa.list()[1]:
        linha = linha.decode()
        if "\\All" not in linha and "\\Junk" not in linha:
            continue
        caixa.select(linha.split(' "/" ')[1], readonly=True)
        for i in caixa.search(None, f'(SINCE "{INICIO:%d-%b-%Y}" SUBJECT "sair")')[1][0].split():
            h = email.message_from_bytes(caixa.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")[1][0][1])
            if (h.get("Subject") or "").strip().lower() == "sair":
                pediram.add(parseaddr(h.get("From") or "")[1].strip().lower())
    caixa.logout()
    with nuvem._conectar().begin() as con:
        recebeu = {r[0] for r in con.execute(text("select distinct email from campanha.divulgacao_envios"))}
        ja = set(con.execute(text("select email from campanha.descadastro")).scalars())
        novos = sorted((pediram & recebeu) - ja)
        for e in novos:
            con.execute(text("insert into campanha.descadastro (email, origem) values (:e, 'resposta') on conflict do nothing"), {"e": e})
    return novos


def compraram(desde: datetime = INICIO) -> set:
    """E-mails com pedido no site desde 01/11, ou desde `desde` (cancelado não conta)."""
    q = """query($c:String,$q:String!){orders(first:100, after:$c, query:$q){pageInfo{hasNextPage endCursor}
      nodes{email cancelledAt test customer{defaultEmailAddress{emailAddress}}}}}"""
    filtro = f"created_at:>='{desde.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}'"
    saida, c = set(), None
    while True:
        d = _g(q, {"c": c, "q": filtro})["orders"]
        for o in d["nodes"]:
            if o["cancelledAt"] or o["test"]:
                continue
            for e in (o["email"], ((o["customer"] or {}).get("defaultEmailAddress") or {}).get("emailAddress")):
                if e:
                    saida.add(e.strip().lower())
        if not d["pageInfo"]["hasNextPage"]:
            return saida
        c = d["pageInfo"]["endCursor"]


def _sinais(qual: str) -> tuple:
    """Quem recebeu `qual`, quem abriu e quem clicou (por e-mail)."""
    with nuvem._conectar().connect() as con:
        receberam = set(con.execute(text("select email from campanha.divulgacao_envios where qual = :q"), {"q": qual}).scalars())
        abriram = set(con.execute(text(
            "select distinct e.email from campanha.divulgacao_aberturas a join campanha.divulgacao_envios e using (token)"
            " where e.qual = :q"), {"q": qual}).scalars())
        clicaram = set(con.execute(text(
            "select distinct e.email from avisos.regua_cliques c join campanha.divulgacao_envios e"
            " on c.pedido = 'div:' || e.token where e.qual = :q"), {"q": qual}).scalars())
    return receberam, abriram, clicaram


def fila(qual: str) -> list:
    """[(pessoa, versão)] para o e-mail `qual` (d2 se divide em d2a e d2b)."""
    pessoas = lista()
    comprou = compraram(D4_SAIU) if qual == "d5" else compraram()
    with nuvem._conectar().connect() as con:
        ja = {r[0] for r in con.execute(text("select id from avisos.enviados where id like 'div:%'"))}
    saida = []
    if qual == "d2":
        receberam, abriram, clicaram = _sinais("d1")
    for p in pessoas:
        e = p["email"]
        # O d4 (fim de semana, 27/11) vai também para quem já comprou; o d5 só pula quem comprou depois do d4.
        if e in comprou and qual != "d4":
            continue
        if qual == "d2":
            if e not in receberam or e in clicaram:
                continue
            versao = "d2b" if e in abriram else "d2a"
        else:
            versao = qual
        if f"div:{qual}:{e}" in ja:
            continue
        saida.append((p, versao))
    return saida


# Peças --------------------------------------------------------------------------

_PRODUTOS = """query($ids:[ID!]!){nodes(ids:$ids){... on Product{id title handle status
  featuredMedia{preview{image{url}}}
  variants(first:20){nodes{title inventoryQuantity}}}}}"""
ORDEM_TAMANHOS = ["PP", "P", "M", "G", "GG", "U"]


def pecas(n: int = 6) -> list:
    """As peças com maior desconto, uma de cada tipo (corset, calça, top...),
    com os tamanhos que ainda têm estoque agora."""
    with nuvem._conectar().connect() as con:
        sale = con.execute(text(
            "select produto_id, max(desconto) as desconto, min(preco_sale) as por, max(riscado_sale) as de"
            " from campanha.sale_precos group by produto_id")).mappings().all()
    info = {p["id"]: p for p in _g(_PRODUTOS, {"ids": [s["produto_id"] for s in sale]})["nodes"] if p}
    linhas = []
    for s in sale:
        p = info.get(s["produto_id"])
        if not p or p["status"] != "ACTIVE" or not p["featuredMedia"]:
            continue
        tams = [v["title"] for v in p["variants"]["nodes"] if (v["inventoryQuantity"] or 0) > 0]
        if not tams:
            continue
        tams.sort(key=lambda t: ORDEM_TAMANHOS.index(t) if t in ORDEM_TAMANHOS else 99)
        estoque = sum(max(0, v["inventoryQuantity"] or 0) for v in p["variants"]["nodes"])
        linhas.append({"nome": p["title"], "tipo": p["title"].split(" ")[0], "url": f"https://annis.store/products/{p['handle']}",
                       "img": p["featuredMedia"]["preview"]["image"]["url"].split("?")[0] + "?width=560",
                       "desconto": float(s["desconto"]), "de": float(s["de"]), "por": float(s["por"]),
                       "tamanhos": ", ".join("Único" if t in ("U", "Default Title") else t for t in tams), "estoque": estoque})
    linhas.sort(key=lambda x: (-x["desconto"], -x["estoque"]))
    escolhidas, tipos = [], set()
    for x in linhas:
        if x["tipo"] not in tipos:
            escolhidas.append(x)
            tipos.add(x["tipo"])
    return escolhidas[:n]


_NOVAS = """query($ids:[ID!]!){nodes(ids:$ids){... on Product{id title handle status createdAt
  featuredMedia{preview{image{url}}}
  variants(first:20){nodes{title availableForSale}}}}}"""


def pecas_novas(n: int = 6) -> list:
    """Peças das coleções novas com os 10% do fim de semana (campanha.bf_precos),
    as mais novas primeiro, uma de cada tipo, só as que ainda estão à venda."""
    with nuvem._conectar().connect() as con:
        bf = con.execute(text(
            "select produto_id, max(preco_antes) as de, min(preco_bf) as por from campanha.bf_precos group by produto_id"
        )).mappings().all()
    info = {p["id"]: p for p in _g(_NOVAS, {"ids": [b["produto_id"] for b in bf]})["nodes"] if p}
    linhas = []
    for b in bf:
        p = info.get(b["produto_id"])
        if not p or p["status"] != "ACTIVE" or not p["featuredMedia"]:
            continue
        if not any(v["availableForSale"] for v in p["variants"]["nodes"]):
            continue
        de, por = float(b["de"]), float(b["por"])
        linhas.append({"nome": p["title"], "tipo": p["title"].split(" ")[0], "url": f"https://annis.store/products/{p['handle']}",
                       "img": p["featuredMedia"]["preview"]["image"]["url"].split("?")[0] + "?width=560",
                       "desconto": round(1 - por / de, 2), "de": de, "por": por, "tamanhos": "", "criado": p["createdAt"]})
    linhas.sort(key=lambda x: x["criado"], reverse=True)
    escolhidas, tipos = [], set()
    for x in linhas:
        if x["tipo"] not in tipos:
            escolhidas.append(x)
            tipos.add(x["tipo"])
    return escolhidas[:n]


_SALE_AO_VIVO = """query($h:String!){collectionByHandle(handle:$h){products(first:100){nodes{id title handle status
  featuredMedia{preview{image{url}}}
  variants(first:20){nodes{price compareAtPrice availableForSale}}}}}}"""


def sale_ao_vivo(n: int = 4, handle: str = "novembro-annis") -> list:
    """As peças da sale com mais desconto, pelo preço que está no site agora
    (o fim de semana de 27/11 aprofundou a sale para até 45%), uma de cada tipo."""
    linhas = []
    for p in _g(_SALE_AO_VIVO, {"h": handle})["collectionByHandle"]["products"]["nodes"]:
        vs = [v for v in p["variants"]["nodes"] if v["availableForSale"] and v["compareAtPrice"]
              and float(v["compareAtPrice"]) > float(v["price"])]
        if p["status"] != "ACTIVE" or not p["featuredMedia"] or not vs:
            continue
        v = max(vs, key=lambda v: 1 - float(v["price"]) / float(v["compareAtPrice"]))
        de, por = float(v["compareAtPrice"]), float(v["price"])
        linhas.append({"nome": p["title"], "tipo": p["title"].split(" ")[0], "url": f"https://annis.store/products/{p['handle']}",
                       "img": p["featuredMedia"]["preview"]["image"]["url"].split("?")[0] + "?width=560",
                       "desconto": 1 - por / de, "de": de, "por": por, "tamanhos": ""})
    linhas.sort(key=lambda x: -x["desconto"])
    escolhidas, tipos = [], set()
    for x in linhas:
        if x["tipo"] not in tipos:
            escolhidas.append(x)
            tipos.add(x["tipo"])
    return escolhidas[:n]


def itens_de(versao: str):
    """Peças do e-mail. O d4 leva duas grades: peças novas e a sale."""
    if modelos.textos()["divulgacao"][versao].get("pecas_novas"):
        return {"novas": pecas_novas(4), "sale": sale_ao_vivo(4)}
    return pecas()


# Montagem -----------------------------------------------------------------------

def _reais(v: float) -> str:
    # Com centavos só quando tem (os 10% do fim de semana dão R$ 628,20).
    if round(v, 2) != round(v):
        return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {v:,.0f}".replace(",", ".")


def _banner(img: str, link: str) -> str:
    return (f'<tr><td align="center" style="padding:0;"><a href="{link}"><img src="{img}" width="600" alt="Novembro Annis" '
            f'style="width:100%;max-width:600px;height:auto;display:block;"></a></td></tr>')


def _fotos(fotos: list) -> str:
    """Fotos do lançamento lado a lado, cada uma levando à sua página."""
    cel = [f'<td width="50%" valign="top" style="width:50%;padding:0 6px 12px 6px;"><a href="{f["link"]}">'
           f'<img src="{f["img"]}" width="256" alt="{B.esc(f["alt"])}" style="width:100%;height:auto;display:block;background:#efe3d6;"></a></td>'
           for f in fotos]
    linhas = "".join("<tr>" + "".join(cel[i:i + 2]) + "</tr>" for i in range(0, len(cel), 2))
    return (f'<tr><td class="px" style="padding:4px 38px 0 38px;">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{linhas}</table></td></tr>')


def _foto_abertura(f: dict) -> str:
    """Foto do lançamento de ponta a ponta, sem texto por cima (Pedro, 18/11:
    o título sobre a foto deixava a abertura bagunçada)."""
    return (f'<tr><td align="center" style="padding:0;"><a href="{f["link"]}"><img src="{f["img"]}" width="600" '
            f'alt="{B.esc(f["alt"])}" style="width:100%;max-width:600px;height:auto;display:block;background:#efe3d6;"></a></td></tr>')


def _sale_curta(s: dict, itens: list, link: str, link_regulamento: str) -> str:
    """A sale no fim do e-mail de lançamento: bloco bege claro com a oferta, três
    peças com o desconto e o botão marrom; as regras numa linha pequena embaixo.
    (Pedro, 18/11: o bloco marrom cheio pesava demais.)"""
    fundo = "#f3e6d8"
    cel = "".join(
        f'<td width="33%" valign="top" style="width:33%;padding:0 5px;"><a href="{x["url"]}" style="text-decoration:none;color:{B.TINTA};">'
        f'<img src="{x["img"]}" width="160" alt="{B.esc(x["nome"])}" style="width:100%;height:auto;display:block;background:#efe3d6;">'
        f'<p style="margin:8px 0 0 0;font-family:{B.SERIF};font-size:14px;line-height:1.25;color:{B.TINTA};">{B.esc(x["nome"].split(" - ")[0])}</p>'
        f'<p style="margin:2px 0 0 0;font-size:12px;color:{B.TINTA};"><span style="text-decoration:line-through;color:{B.APOIO};">{_reais(x["de"])}</span>'
        f'&nbsp; {_reais(x["por"])}</p></a></td>' for x in itens[:3])
    bloco = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
             f'<td align="center" bgcolor="{fundo}" style="background:{fundo};padding:30px 22px 28px 22px;text-align:center;">'
             f'{B._eyebrow(s["eyebrow"])}'
             f'<p style="margin:0;font-family:{B.SERIF};font-weight:300;font-size:44px;line-height:1.05;color:{B.MARROM};">{B.esc(s["titulo"])}</p>'
             f'<p style="margin:4px 0 0 0;font-family:{B.SERIF};font-weight:300;font-size:20px;color:{B.MARROM};">{B.esc(s["sub"])}</p>'
             f'<p style="margin:12px 0 22px 0;font-size:13px;color:{B.TINTA};">{B.esc(s["texto"])}</p>'
             f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>{cel}</tr></table>'
             f'<div style="padding-top:24px;">{B._botao(s["botao"], link)}</div></td></tr></table>'
             f'<p style="margin:14px 0 0 0;font-size:11.5px;line-height:1.5;color:{B.APOIO};text-align:center;">{B.esc(s["nota"])} '
             f'<a href="{link_regulamento}" style="color:{B.APOIO};">Ver o regulamento</a></p>')
    return B._sec(bloco, topo=22, base=10, alinhar="center")


def _cartao(x: dict, restam: str, comprar: str) -> str:
    """Foto, nome e uma linha de preço (de, por e % off). A peça inteira é o link."""
    tam = (f'<p style="margin:2px 0 0 0;font-size:11.5px;color:{B.APOIO};">{B.esc(restam.format(tamanhos=x["tamanhos"]))}</p>'
           if restam else "")
    return f"""<td width="50%" valign="top" style="width:50%;padding:0 6px 22px 6px;">
<a href="{x['url']}" style="text-decoration:none;color:{B.TINTA};"><img src="{x['img']}" width="248" alt="{B.esc(x['nome'])}" style="width:100%;height:auto;display:block;background:#efe3d6;">
<p style="margin:10px 0 0 0;font-family:{B.SERIF};font-size:17px;line-height:1.25;color:{B.TINTA};">{B.esc(x['nome'])}</p>
<p style="margin:4px 0 0 0;font-size:13px;color:{B.TINTA};"><span style="text-decoration:line-through;color:{B.APOIO};">{_reais(x['de'])}</span>&nbsp; {_reais(x['por'])}&nbsp; <span style="color:{B.MARROM};font-weight:500;">{int(x['desconto'] * 100 + 0.01)}% off</span></p></a>
{tam}</td>"""


def _grade(rotulo: str, itens: list, restam: str, comprar: str) -> str:
    linhas = "".join("<tr>" + "".join(_cartao(x, restam, comprar) for x in itens[i:i + 2]) + "</tr>" for i in range(0, len(itens), 2))
    return (f'<tr><td class="px" style="padding:10px 38px 6px 38px;"><div style="padding:0 6px;">{B._eyebrow(rotulo)}</div>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{linhas}</table></td></tr>')


def _oferta(partes: list, link: str, nota: str = "") -> str:
    """Sale e cashback lado a lado, como as chamadas da página da coleção:
    sem fundo, texto marrom e uma linha fina no meio. Com três partes (d4, 27/11)
    o número grande diminui para caber; a nota vai embaixo, em letra pequena."""
    largura = f"{100 // len(partes)}%"
    tamanho, classe = (38, "oferta-g") if len(partes) <= 2 else (30, "oferta-g3")
    celulas = []
    for k, (rotulo, grande, pequeno) in enumerate(partes):
        borda = f"border-left:1px solid {B.LINHA};" if k else ""
        celulas.append(f'<td width="{largura}" valign="top" align="center" style="width:{largura};padding:4px 8px;text-align:center;{borda}">'
                       f'<p style="margin:0;font-size:10.5px;letter-spacing:0.18em;text-transform:uppercase;color:{B.MARROM};">{B.esc(rotulo)}</p>'
                       f'<p class="{classe}" style="margin:6px 0 0 0;font-family:{B.SERIF};font-weight:300;font-size:{tamanho}px;line-height:1.1;color:{B.MARROM};white-space:nowrap;">{B.esc(grande)}</p>'
                       f'<p style="margin:4px 0 0 0;font-size:12px;line-height:1.4;color:{B.MARROM};opacity:0.85;">{B.esc(pequeno)}</p></td>')
    rodape = (f'<p style="margin:10px 0 0 0;font-size:11.5px;text-align:center;color:{B.APOIO};">{B.esc(nota)}</p>' if nota else "")
    return (f'<tr><td class="px" style="padding:8px 44px 14px 44px;"><a href="{link}" style="text-decoration:none;">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
            f'<tr>{"".join(celulas)}</tr></table>{rodape}</a></td></tr>')


def _como(rotulo: str, linhas: list, link_regulamento=None) -> str:
    itens = "".join(f'<tr><td style="padding:8px 0;border-top:1px solid {B.LINHA};font-size:13px;">{B.esc(l)}</td></tr>' for l in linhas)
    regulamento = (f'<p style="margin:10px 0 0 0;font-size:12px;"><a href="{link_regulamento}" style="color:{B.MARROM};">'
                   f"Ver o regulamento</a></p>") if link_regulamento else ""
    return B._sec(f'{B._eyebrow(rotulo)}<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
                  f"{itens}</table>{regulamento}", topo=4, base=14)


def _corpo_sale(versao: str, t: dict, d: dict, itens: list) -> list:
    """Corpo dos e-mails da sale (d1, d2, d4): texto, oferta, peças e regras."""
    linhas = []
    linhas.append(B.texto(t["texto"], t["eyebrow"], t["titulo"]))
    if versao == "d3":
        if t.get("fotos"):
            linhas.append(_fotos(t["fotos"]))
        linhas.append(B.botao(t["botao_lancamento"], t["link_lancamento"]))
    # O banner já traz a oferta; o bloco de sale e cashback só entra sem ele (Pedro, 31/10).
    # Cada e-mail pode trocar oferta, link, rótulo e regras (d4, 27/11).
    link = t.get("link_colecao", d["link_colecao"])
    if not (d.get("banner") and versao != "d3") or t.get("sem_banner"):
        linhas.append(_oferta(t.get("oferta", d["oferta"]), link, t.get("nota_oferta", "")))
    linhas.append(B.botao(t["botao_topo"], link))
    if isinstance(itens, dict):
        # d4: as peças novas com o preço riscado e, logo abaixo, as de maior desconto da sale (Pedro, 27/11).
        linhas.append(_grade(t["rotulo_novas"], itens["novas"], "", d["comprar"]))
        linhas.append(B.botao(t["botao_novas"], link))
        linhas.append(_grade(t["rotulo_sale"], itens["sale"], "", d["comprar"]))
        linhas.append(B.botao(t["botao"], t.get("link_sale", d["link_colecao"])))
    else:
        linhas.append(_grade(t.get("rotulo_pecas", d["rotulo_pecas"]), itens, d["restam"] if versao in COM_TAMANHOS else "", d["comprar"]))
        linhas.append(B.botao(t["botao"], link))
    linhas.append(_como(d["rotulo_como"], t.get("como", d["como"]), None if t.get("sem_regulamento") else d["link_regulamento"]))
    return linhas


def montar(versao: str, nome: str, itens: list) -> dict:
    T = modelos.textos()
    g, d = T["geral"], T["divulgacao"]
    t = modelos._preencher(d[versao], {"virgula_nome": f", {nome}" if nome else ""})
    linhas = [B.faixa(t["faixa"]), B.cabecalho()]
    if t.get("lancamento"):
        # E-mail de lançamento (d3, Bellagio): foto, texto curto, fotos, um botão e a sale no fim.
        linhas += [_foto_abertura(t["abertura"]), B.texto(t["texto"], t["eyebrow"], t["titulo"])]
        if t.get("fotos"):
            linhas.append(_fotos(t["fotos"]))
        linhas.append(B.botao(t["botao_lancamento"], t["link_lancamento"]))
        linhas.append(_sale_curta(t["sale"], itens, d["link_colecao"], d["link_regulamento"]))
    elif d.get("banner") and versao != "d3" and not t.get("sem_banner"):
        linhas.append(_banner(d["banner"], d["link_colecao"]))
    else:
        # O d3 abre com a foto do lançamento quando o texto traz uma (Bellagio, 18/11),
        # ou vai direto ao texto com sem_abertura.
        if t.get("abertura"):
            # Foto limpa, sem título por cima, como no d3 (d4: foto 757, Pedro, 27/11).
            linhas.append(_foto_abertura(t["abertura"]))
        elif not t.get("sem_abertura"):
            linhas.append(B.abertura(t.get("imagem") or modelos.ABERTURA, t["hero_titulo"], t["hero_sub"]))
    if not t.get("lancamento"):
        linhas += _corpo_sale(versao, t, d, itens)
    links = [(a, b.replace("{whatsapp}", B.link_whatsapp(g["whatsapp"], "Oi, vi o Novembro Annis"))) for a, b in g["rodape_links"]]
    rodape = B.rodape(g["rodape"], links, g["empresa"])
    # O link de sair entra depois de com_cliques (não é clique de interesse).
    rodape = rodape.replace("</td></tr>", f'<p style="margin:14px 0 0 0;"><a href="{{SAIR}}" style="color:{B.APOIO};font-size:11px;">'
                                          f'{B.esc(d["sair"])}</a></p>{{PIXEL}}</td></tr>', 1)
    linhas.append(rodape)
    html = _marcar(B.documento(t["assunto"], t["previa"], linhas), versao)
    return {"assunto": t["assunto"], "html": html, "texto": modelos._texto_plano(html, t["previa"])}


def _marcar(html: str, versao: str) -> str:
    """Marca os links da loja, para o rastreio do site mostrar o e-mail como origem
    (o clique passa por /pages/ir, que redireciona sem levar referência nenhuma)."""
    marca = f"utm_source=email&amp;utm_medium=email&amp;utm_campaign=novembro-annis&amp;utm_content={versao}"
    return re.sub(r'href="(https://annis\.store[^"]*)"',
                  lambda m: f'href="{m[1]}{"&amp;" if "?" in m[1] else "?"}{marca}"', html)


def _finalizar(html: str, texto: str, token: str) -> tuple:
    pixel = f'<img src="{PIXEL}{token}" width="1" height="1" alt="" style="display:block;width:1px;height:1px;border:0;">'
    html = html.replace("{SAIR}", SAIR + token).replace("{PIXEL}", pixel)
    texto = texto.replace("({SAIR})", f"({SAIR}{token})")
    return html, texto


# Envio --------------------------------------------------------------------------

def _telegram(texto: str) -> None:
    from campanha.cashback import _telegram as t
    try:
        t(texto)
    except Exception as e:  # aviso não derruba o envio
        print(f"Telegram: {e}")


def enviar(qual: str, simular: bool = False) -> None:
    agora = datetime.now(BRT)
    ini, fim = JANELA[qual]
    if not simular and not (ini <= agora < fim):
        raise SystemExit(f"{qual} fora da janela ({ini:%d/%m %Hh} a {fim:%d/%m %Hh}); nada enviado")
    d = modelos.textos()["divulgacao"]
    versoes = ("d2a", "d2b") if qual == "d2" else (qual,)
    falta = [v for v in versoes if not d[v].get("aprovado")]
    if falta and not simular:
        _telegram(f"E-mail {qual} do Novembro Annis não saiu: falta aprovar o texto ({', '.join(falta)}).")
        raise SystemExit(f"{qual}: falta aprovar {falta}")
    if not simular:
        try:
            print("saíram pelo botão do e-mail:", len(sairam_por_email()))
        except Exception as e:  # sem ler a caixa o envio segue, com aviso
            _telegram(f"Não consegui ler os pedidos de saída da caixa antes do e-mail {qual}: {type(e).__name__}.")
    itens = itens_de(versoes[0])
    fila_ = fila(qual)
    print(f"{qual}: {len(fila_)} na fila, {len(itens)} peças")
    contagem, erros, copia_feita = Counter(), [], set()
    # Andamento no Telegram: começo, cada 10% e o fim (Pedro, 29/11).
    total, proximo = len(fila_), 10
    if not simular and total:
        _telegram(f"E-mail {qual} do Novembro Annis começou a sair para {total} pessoas.")
    for p, versao in fila_:
        m = montar(versao, p["nome"], itens)
        if simular:
            contagem[(versao, p["grupo"])] += 1
            continue
        token = secrets.token_urlsafe(9)
        try:
            with nuvem._conectar().begin() as con:
                con.execute(text("insert into campanha.divulgacao_envios (token, email, nome, grupo, qual)"
                                 " values (:t, :e, :n, :g, :q)"), {"t": token, "e": p["email"], "n": p["nome"], "g": p["grupo"], "q": versao})
                html, texto = motor.com_cliques(con, m["html"], m["texto"], f"div:{token}", versao, "no_ar", False)
                html, texto = _finalizar(html, texto, token)
                cab = {"List-Unsubscribe": f"<{SAIR}{token}>, <mailto:{CONTATO}?subject=sair>"}
                # Uma cópia de cada versão na contato@, para conferência.
                cco = [] if versao in copia_feita else [CONTATO]
                mid = gmail.enviar(p["email"], m["assunto"], html, texto, cco=cco, cabecalhos=cab, remetente=REMETENTE)
                copia_feita.add(versao)
                con.execute(text("update campanha.divulgacao_envios set message_id = :m where token = :t"), {"m": mid, "t": token})
                con.execute(text("insert into avisos.enviados (id, tipo) values (:i, :t) on conflict do nothing"),
                            {"i": f"div:{qual}:{p['email']}", "t": f"divulgação {versao}"})
            contagem[(versao, p["grupo"])] += 1
            feito = sum(contagem.values()) * 100 // total
            if feito >= proximo and feito < 100:
                _telegram(f"E-mail {qual}: {feito // 10 * 10}% enviado ({sum(contagem.values())} de {total}).")
                proximo = feito // 10 * 10 + 10
        except Exception as e:
            erros.append(f"{type(e).__name__}: {e}"[:160])
            if len(erros) >= 5:
                break
        time.sleep(PAUSA)
    resumo = ", ".join(f"{v} {g}: {n}" for (v, g), n in sorted(contagem.items())) or "ninguém"
    print(("(simulado) " if simular else "") + resumo)
    if not simular:
        msg = f"E-mail {qual} do Novembro Annis saiu para {sum(contagem.values())} pessoas ({resumo})."
        if erros:
            msg += f" {len(erros)} erro(s), o primeiro: {erros[0]}"
        _telegram(msg)
        if erros:
            raise SystemExit(1)


def previa(versoes=("d1", "d2a", "d2b", "d3", "d4")) -> None:
    for versao in versoes:
        m = montar(versao, "Michelle", itens_de(versao))
        html, texto = _finalizar(m["html"], m["texto"], "previa")
        gmail.enviar(CONTATO, f"[prévia divulgação {versao}] {m['assunto']}", html, texto, remetente=REMETENTE)
        print(f"{versao}: {m['assunto']}")


def status() -> None:
    with nuvem._conectar().connect() as con:
        envios = con.execute(text(
            "select e.qual, e.grupo, count(distinct e.token) as enviados,"
            " count(distinct a.token) as abriram,"
            " count(distinct c.pedido) as clicaram"
            " from campanha.divulgacao_envios e"
            " left join campanha.divulgacao_aberturas a on a.token = e.token"
            " left join avisos.regua_cliques c on c.pedido = 'div:' || e.token"
            " group by 1, 2 order by 1, 2")).mappings().all()
        por_email = {}
        for r in con.execute(text("select email, qual from campanha.divulgacao_envios")):
            por_email.setdefault(r[0], set()).add(r[1])
        sairam = con.execute(text("select count(*) from campanha.descadastro")).scalar()
    comprou = compraram() & set(por_email)
    print("e-mail  grupo     enviados  abriram  clicaram")
    for r in envios:
        print(f"{r['qual']:7} {r['grupo']:9} {r['enviados']:8} {r['abriram']:8} {r['clicaram']:9}")
    print(f"\ncompraram depois de receber: {len(comprou)} · saíram da lista: {sairam}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["previa"]:
        previa(tuple(args[1:]) or ("d1", "d2a", "d2b", "d3", "d4"))
    elif args[:1] == ["enviar"] and len(args) > 1 and args[1] in JANELA:
        enviar(args[1], "--simular" in args)
    elif args[:1] == ["status"]:
        status()
    else:
        print(__doc__)
