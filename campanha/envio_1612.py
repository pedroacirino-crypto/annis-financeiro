"""Aviso "Envio a partir de 16/12" no topo da descrição dos produtos, 10/12/2026.

    python campanha/envio_1612.py aplicar [--simular]
    python campanha/envio_1612.py retirar [--simular]
    python campanha/envio_1612.py status

Pedido do Pedro em 10/12: todos os produtos ativos ganham, na primeira linha da
descrição, "Envio a partir de 16/12" em negrito. O prazo do checkout sobe junto
pelas regras da Frenet (uma por dia, com vigência até 15/12, só para as peças a
pronta entrega; as sob encomenda já terminam a produção depois de 16/12).

A retirada é automática na manhã de 16/12: o pg_cron do Supabase dispara o
workflow envio-1612.yml (campanha/envio_1612.sql), que roda "retirar" e avisa
no Telegram. O parágrafo tem uma marca própria (data-annis="envio-1612"), então
"retirar" só tira o que "aplicar" pôs, e rodar duas vezes não duplica.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import shopify_client  # noqa: E402

AVISO = '<p data-annis="envio-1612"><strong>Envio a partir de 16/12</strong></p>'
MARCA = re.compile(r'<p data-annis="envio-1612">.*?</p>\s*', re.S)

_LISTA = """query($c:String){products(first:100, after:$c, query:"status:active"){
  pageInfo{hasNextPage endCursor} nodes{id title descriptionHtml}}}"""
_GRAVA = """mutation($p:ProductUpdateInput!){productUpdate(product:$p){
  product{id} userErrors{field message}}}"""


def ativos():
    c, out = None, []
    while True:
        d = shopify_client._graphql(_LISTA, {"c": c})["products"]
        out += d["nodes"]
        if not d["pageInfo"]["hasNextPage"]:
            return out
        c = d["pageInfo"]["endCursor"]


def _gravar(p, html):
    r = shopify_client._graphql(_GRAVA, {"p": {"id": p["id"], "descriptionHtml": html}})["productUpdate"]
    if r["userErrors"]:
        raise RuntimeError(f"{p['title']}: {r['userErrors']}")


def aplicar(simular):
    feitos = 0
    for p in ativos():
        if MARCA.search(p["descriptionHtml"]):
            continue
        feitos += 1
        if not simular:
            _gravar(p, AVISO + "\n" + p["descriptionHtml"])
    print(f"aviso colocado em {feitos} produto(s)")


def retirar(simular):
    feitos = 0
    for p in ativos():
        novo = MARCA.sub("", p["descriptionHtml"])
        if novo != p["descriptionHtml"]:
            feitos += 1
            if not simular:
                _gravar(p, novo)
    print(f"aviso retirado de {feitos} produto(s)")


def status():
    ps = ativos()
    com = [p["title"] for p in ps if MARCA.search(p["descriptionHtml"])]
    print(f"{len(com)} de {len(ps)} produtos ativos com o aviso")
    return len(com)


if __name__ == "__main__":
    acao = sys.argv[1] if len(sys.argv) > 1 else "status"
    simular = "--simular" in sys.argv
    {"aplicar": lambda: aplicar(simular), "retirar": lambda: retirar(simular), "status": status}[acao]()
