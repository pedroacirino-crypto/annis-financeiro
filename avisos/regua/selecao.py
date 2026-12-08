"""Seleção de influenciadora na régua, sem pedido na Shopify, 07/12/2026.

Decisão do Pedro (07/12): a seleção de influenciadora não vira pedido na
Shopify (o e-mail da Shopify mostraria valor, a Olist tentaria emitir nota e
todo histórico teria de filtrar a tag). Quem processa é campanha/influenciadoras.py:
baixa no estoque pela API, etiqueta no contrato dos Correios e aviso no grupo.
Aqui cada convite processado vira um "pedido" no mesmo formato do nó da
Shopify que o motor lê (motor.CONSULTA), com a tag "influenciadora", e segue a
régua na versão "presente" (plano.py): sem valores, sem pagamento e sem falar de
compra. O número é INF<id do convite> ("#INF3"), e o código de rastreio vem da
marca etq:INF<id> em avisos.enviados, como nos pedidos da loja.

    python -m avisos.regua.selecao            mostra os convites que a régua vê
"""

from __future__ import annotations

import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import shopify_client  # noqa: E402
from sqlalchemy import text  # noqa: E402

TAG = "influenciadora"

_VARIANTES = '''query($ids:[ID!]!){nodes(ids:$ids){... on ProductVariant{id title sku price image{url}
  product{title featuredImage{url} descriptionHtml}}}}'''


def numero(convite_id) -> str:
    return f"INF{convite_id}"


def variantes(ids: list) -> dict:
    """{variante_id: nó da variante}, numa consulta só."""
    ids = list(dict.fromkeys(str(i) for i in ids))
    if not ids:
        return {}
    nos = shopify_client._graphql(_VARIANTES, {"ids": [f"gid://shopify/ProductVariant/{i}" for i in ids]})["nodes"]
    return {n["id"].split("/")[-1]: n for n in nos if n}


def _iso(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def endereco(d: dict) -> dict:
    """Endereço no formato da Shopify: "Rua, número" no address1 e
    "complemento, bairro" no address2, como o checkout monta e a etiqueta lê."""
    partes = d["nome"].split(" ")
    return {"firstName": partes[0], "name": d["nome"], "address1": f"{d['rua']}, {d['numero']}",
            "address2": ", ".join(x for x in [d.get("complemento"), d["bairro"]] if x),
            "city": d["cidade"], "provinceCode": d["uf"], "zip": f"{d['cep'][:5]}-{d['cep'][5:]}",
            "phone": "+55" + d["telefone"]}


def como_pedido(c: dict, var: dict) -> dict:
    """O convite no formato do pedido da Shopify que plano.montar_pedido lê."""
    d = c["dados"]
    linhas = []
    for i in c["escolha"]:
        v = var.get(str(i["variante_id"])) or {}
        p = v.get("product") or {}
        titulo_var = v.get("title")
        linhas.append({
            "title": p.get("title") or i["titulo"],
            "variantTitle": None if titulo_var in (None, "Default Title") else titulo_var,
            "sku": v.get("sku") or "", "quantity": 1,
            "originalTotalSet": {"shopMoney": {"amount": v.get("price") or "0"}},
            "originalUnitPriceSet": {"shopMoney": {"amount": v.get("price") or "0"}},
            "image": v.get("image"),
            "product": {"featuredImage": p.get("featuredImage"), "descriptionHtml": p.get("descriptionHtml") or ""},
        })
    zero = {"shopMoney": {"amount": "0"}}
    return {
        "name": "#" + numero(c["id"]), "createdAt": _iso(c["enviado_em"]), "cancelledAt": None, "test": False,
        "email": d["email"], "phone": "+55" + d["telefone"], "tags": [TAG],
        "displayFinancialStatus": "PAID", "paymentGatewayNames": [],
        "customer": {"firstName": d["nome"].split(" ")[0], "email": d["email"], "displayName": d["nome"]},
        "shippingAddress": endereco(d),
        "subtotalPriceSet": zero, "totalShippingPriceSet": zero, "totalDiscountsSet": zero, "totalPriceSet": zero,
        "shippingLines": {"nodes": [{"title": c["frete"]}]},
        "lineItems": {"nodes": linhas},
        "fulfillments": [], "refunds": [], "transactions": [],
    }


def pedidos(con, desde: dt.datetime) -> list:
    """Convites já processados (etiqueta feita), dos últimos 60 dias, como pedidos."""
    convites = [dict(r) for r in con.execute(text(
        "select id, nome, frete, enviado_em, escolha, dados from campanha.influ_convites "
        "where processado_em is not null and pedido like 'INF%' and not teste and cancelado_em is null "
        "  and enviado_em >= :d order by id"), {"d": desde}).mappings()]
    if not convites:
        return []
    var = variantes([i["variante_id"] for c in convites for i in c["escolha"]])
    return [como_pedido(c, var) for c in convites]


if __name__ == "__main__":
    import nuvem
    with nuvem._conectar().connect() as con:
        for o in pedidos(con, dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=60)):
            print(o["name"], o["createdAt"], ", ".join(f"{li['title']} {li['variantTitle'] or ''}" for li in o["lineItems"]["nodes"]))
