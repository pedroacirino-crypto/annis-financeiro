"""Seleção de influenciadoras na Shopify, 07/12/2026.

    python campanha/influenciadoras.py convidar "Nome" N handle1 handle2 ... [--pac]
    python campanha/influenciadoras.py listar
    python campanha/influenciadoras.py cancelar <token>
    python campanha/influenciadoras.py processar [--simular]
    python campanha/influenciadoras.py instalar          modelos no tema (rodar de novo se mudar a sale ou o produto)

Pedido do Pedro (07/12): cada influenciadora recebe um link só dela com N peças
para escolher dentre uma lista definida para ela, sem preço e sem pagamento.
Ela escolhe até N, com tamanho, preenche os dados e envia (site.influ_enviar,
campanha/influenciadoras.sql). O "processar" cria o pedido na Shopify: rascunho
com as peças pelo preço cheio, 100% de desconto, frete zero, tag
"influenciadora", e completa como pago. O pedido segue o caminho normal: aviso
no Telegram e régua pós-compra na versão "presente" (sem falar de compra nem de
valores, avisos/regua). Por enquanto os convites saem por aqui; depois vira uma
aba no portal (Pedro: "rodar umas 3 ou 4 aqui antes").

A página é igual à da sale, só sem preço (Pedro, 07/12): cada convite cria uma
coleção oculta com as peças dela (template collection.selecao, fora da busca e
do sitemap) e as peças abrem na página de produto do site (product.selecao).
Os dois templates são cópias dos da loja, feitas pelo "instalar", sem os blocos
de preço e de compra; o snippet annis-selecao (tema/influenciadoras) faz o resto.

Nota fiscal fica de fora da automação (Pedro, 07/12): é remessa em doação,
feita à mão na Olist. Por isso o pedido de influenciadora não entra na fila
de nota (avisos.checar) nem no PDF do dia; etiqueta e rastreio também são à mão.
"""

import json
import os
import re
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import novembro as nv  # noqa: E402
import nuvem  # noqa: E402
import shopify_client  # noqa: E402
from sqlalchemy import text  # noqa: E402

TAG = "influenciadora"
LINK = "https://annis.store/collections/{}?c={}"
PAGINA = "selecao"
_PASTA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tema", "influenciadoras")
TEMA = "gid://shopify/OnlineStoreTheme/161637400611"  # Atelier publicado
TITULO_COLECAO = "Sua seleção"


def _g(q, v=None):
    return shopify_client._graphql(q, v or {})


def _erros(r, chave):
    if r[chave].get("userErrors"):
        raise RuntimeError(f"Shopify {chave}: {r[chave]['userErrors']}")
    return r[chave]


def _eng():
    return nuvem._conectar()


# ── convites ─────────────────────────────────────────────────────────────────

def _ordem_shop(handles: list) -> list:
    """Põe as peças na ordem da aba Shop (coleção shop, ordem manual); as que não estão lá vão para o fim."""
    shop = [n["handle"] for n in _g('query{collectionByHandle(handle:"shop"){products(first:250,sortKey:COLLECTION_DEFAULT)'
                                     '{nodes{handle}}}}')["collectionByHandle"]["products"]["nodes"]]
    return sorted(dict.fromkeys(handles), key=lambda h: shop.index(h) if h in shop else len(shop))


def convidar(nome: str, n: int, handles: list, frete: str = "Sedex") -> str:
    handles = _ordem_shop(handles)
    pecas = []
    for h in handles:
        p = _g('''query($h:String!){productByHandle(handle:$h){title status totalInventory
                  metafield(namespace:"custom", key:"tabela_medidas"){value}}}''', {"h": h})["productByHandle"]
        if not p:
            raise SystemExit(f"peça não encontrada: {h}")
        if p["status"] != "ACTIVE":
            raise SystemExit(f"peça fora da loja ({p['status']}): {h}")
        guia = json.loads(p["metafield"]["value"]) if p.get("metafield") else None
        pecas.append({"handle": h, "titulo": p["title"], "guia": guia})
        print(f"  {p['title']}{'' if guia else '  (sem guia de medidas)'}{'  (sem estoque agora)' if (p['totalInventory'] or 0) <= 0 else ''}")
    if n > len(pecas):
        raise SystemExit(f"N = {n} é maior que a lista ({len(pecas)} peças)")
    token = secrets.token_urlsafe(9)
    colecao = _criar_colecao(handles)
    with _eng().begin() as con:
        con.execute(text("insert into campanha.influ_convites (token, nome, n, pecas, frete, colecao) "
                         "values (:t, :nome, :n, cast(:p as jsonb), :f, :c)"),
                    {"t": token, "nome": nome, "n": n, "p": json.dumps(pecas, ensure_ascii=False), "f": frete, "c": colecao})
    link = LINK.format(colecao, token)
    print(f"{nome}: {n} de {len(pecas)} peças, frete {frete}\n{link}")
    return link


def _criar_colecao(handles: list) -> str:
    """Coleção manual com as peças do convite, na ordem dada, publicada na loja mas
    fora da busca e do sitemap (seo.hidden). O endereço não dá para adivinhar."""
    ids = [_g('query($h:String!){productByHandle(handle:$h){id}}', {"h": h})["productByHandle"]["id"] for h in handles]
    handle = "selecao-" + secrets.token_hex(4)
    c = _erros(_g('mutation($c:CollectionInput!){collectionCreate(input:$c){collection{id handle} userErrors{field message}}}',
                  {"c": {"title": TITULO_COLECAO, "handle": handle, "templateSuffix": "selecao", "sortOrder": "MANUAL",
                         "products": ids, "seo": {"title": TITULO_COLECAO},
                         "metafields": [{"namespace": "seo", "key": "hidden", "type": "number_integer", "value": "1"}]}}),
               "collectionCreate")["collection"]
    _erros(_g(nv._PUBLICA, {"id": c["id"], "p": [{"publicationId": nv._publicacao()}]}), "publishablePublish")
    return c["handle"]


def _despublicar(handle: str) -> None:
    c = _g('query($h:String!){collectionByHandle(handle:$h){id}}', {"h": handle})["collectionByHandle"]
    if c:
        _erros(_g(nv._DESPUBLICA, {"id": c["id"], "p": [{"publicationId": nv._publicacao()}]}), "publishableUnpublish")


def listar() -> None:
    with _eng().connect() as con:
        for r in con.execute(text("select token, nome, n, jsonb_array_length(pecas) total, criado_em, cancelado_em, "
                                  "enviado_em, processado_em, pedido, erro, colecao from campanha.influ_convites order by id")).mappings():
            estado = ("cancelado" if r["cancelado_em"] else f"pedido {r['pedido']}" if r["pedido"]
                      else f"ERRO: {r['erro']}" if r["erro"] else "enviado, aguardando" if r["enviado_em"] else "aberto")
            print(f"{r['nome']:24} {r['n']} de {r['total']:2}  {r['criado_em']:%d/%m}  {estado:28} {LINK.format(r['colecao'], r['token'])}")


def cancelar(token: str) -> None:
    with _eng().begin() as con:
        r = con.execute(text("update campanha.influ_convites set cancelado_em = now() "
                             "where token = :t and enviado_em is null and cancelado_em is null returning colecao"), {"t": token}).first()
    if r and r.colecao:
        _despublicar(r.colecao)
    print("cancelado" if r else "nada a cancelar (link não existe, já foi enviado ou já estava cancelado)")


# ── pedido na Shopify ────────────────────────────────────────────────────────

def _pegar() -> list:
    with _eng().begin() as con:
        return [dict(r) for r in con.execute(text(
            "update campanha.influ_convites set processando = now() "
            "where enviado_em is not null and processado_em is null and erro is null and cancelado_em is null and not teste "
            "  and (processando is null or processando < now() - interval '10 minutes') "
            "returning *")).mappings()]


def _disponivel(variantes: list) -> dict:
    ids = [f"gid://shopify/ProductVariant/{v}" for v in variantes]
    d = _g('query($ids:[ID!]!){nodes(ids:$ids){... on ProductVariant{id availableForSale product{status}}}}', {"ids": ids})
    return {n["id"].split("/")[-1]: bool(n["availableForSale"] and n["product"]["status"] == "ACTIVE")
            for n in d["nodes"] if n}


def _entrada(c: dict) -> dict:
    d = c["dados"]
    partes = d["nome"].split(" ")
    endereco = {"firstName": partes[0], "lastName": " ".join(partes[1:]), "address1": f"{d['rua']}, {d['numero']}",
                "address2": " - ".join(x for x in [d.get("complemento"), d["bairro"]] if x), "city": d["cidade"],
                "provinceCode": d["uf"], "zip": f"{d['cep'][:5]}-{d['cep'][5:]}", "countryCode": "BR",
                "phone": "+55" + d["telefone"]}
    return {
        "lineItems": [{"variantId": f"gid://shopify/ProductVariant/{i['variante_id']}", "quantity": 1} for i in c["escolha"]],
        "appliedDiscount": {"valueType": "PERCENTAGE", "value": 100.0, "title": "Seleção influenciadora"},
        "shippingLine": {"title": c["frete"], "priceWithCurrency": {"amount": "0.00", "currencyCode": "BRL"}},
        "email": d["email"], "phone": "+55" + d["telefone"],
        "shippingAddress": endereco, "billingAddress": endereco,
        "localizedFields": [{"key": "TAX_CREDENTIAL_BR", "value": d["cpf"]}],
        "tags": [TAG],
        "customAttributes": [{"key": "origem", "value": TAG}],
        "note": f"Seleção de influenciadora: {c['nome']}. Nota fiscal de remessa em doação, à mão.",
    }


def _telegram(texto: str) -> None:
    with _eng().begin() as con:
        con.execute(text("select avisos.telegram(:t)"), {"t": texto})


def processar(simular: bool = False) -> None:
    convites = _pegar() if not simular else _pendentes()
    for c in convites:
        try:
            disp = _disponivel([i["variante_id"] for i in c["escolha"]])
            faltam = [f"{i['titulo']} {i['tamanho']}" for i in c["escolha"] if not disp.get(str(i["variante_id"]))]
            if faltam:
                raise RuntimeError("esgotou depois da escolha: " + ", ".join(faltam))
            entrada = _entrada(c)
            print(f"{c['nome']}: " + ", ".join(f"{i['titulo']} {i['tamanho']}" for i in c["escolha"]))
            if simular:
                print(json.dumps({k: v for k, v in entrada.items() if k not in ("localizedFields",)}, ensure_ascii=False)[:600])
                continue
            r = _erros(_g('mutation($i:DraftOrderInput!){draftOrderCreate(input:$i){draftOrder{id} userErrors{field message}}}',
                          {"i": entrada}), "draftOrderCreate")
            rascunho = r["draftOrder"]["id"]
            r = _erros(_g('mutation($id:ID!){draftOrderComplete(id:$id){draftOrder{order{id name totalPriceSet{shopMoney{amount}}}} '
                          'userErrors{field message}}}', {"id": rascunho}), "draftOrderComplete")
            pedido = r["draftOrder"]["order"]
            if float(pedido["totalPriceSet"]["shopMoney"]["amount"]) != 0:
                _telegram(f"Atenção: pedido {pedido['name']} da seleção de {c['nome']} saiu com total diferente de zero. Conferir na Shopify.")
            with _eng().begin() as con:
                con.execute(text("update campanha.influ_convites set processado_em = now(), processando = null, pedido = :p where id = :id"),
                            {"p": pedido["name"], "id": c["id"]})
            print(f"  pedido {pedido['name']}")
        except Exception as e:
            print(f"  ERRO {c['nome']}: {e}")
            if simular:
                continue
            with _eng().begin() as con:
                con.execute(text("update campanha.influ_convites set erro = :e, processando = null where id = :id"),
                            {"e": str(e)[:500], "id": c["id"]})
            _telegram(f"Seleção de influenciadora ({c['nome']}) não virou pedido: {str(e)[:300]}")


def _pendentes() -> list:
    with _eng().connect() as con:
        return [dict(r) for r in con.execute(text(
            "select * from campanha.influ_convites where enviado_em is not null and processado_em is null "
            "and erro is null and cancelado_em is null")).mappings()]


# ── modelos no tema ──────────────────────────────────────────────────────────

def _json_tema(arquivo: str) -> dict:
    corpo = nv._arquivo_tema(arquivo)
    return json.loads(re.sub(r"^\s*/\*.*?\*/", "", corpo, flags=re.S))


def _secao_selecao() -> dict:
    return {"type": "custom-liquid", "settings": {"custom_liquid": "{% render 'annis-selecao' %}"}}


def _sem_blocos(blocos: dict, tipos: set) -> None:
    """Tira, em qualquer nível, os blocos destes tipos (e da ordem)."""
    for k in [k for k, b in blocos.items() if b.get("type") in tipos]:
        del blocos[k]
    for b in blocos.values():
        _sem_blocos(b.get("blocks", {}), tipos)
        if "block_order" in b:
            b["block_order"] = [k for k in b["block_order"] if k in b.get("blocks", {})]


def _colecao_selecao() -> dict:
    """A coleção da sale (collection.json), sem o preço nos cards."""
    t = _json_tema("templates/collection.json")
    for sec in t["sections"].values():
        _sem_blocos(sec.get("blocks", {}), {"price"})
        if "block_order" in sec:
            sec["block_order"] = [k for k in sec["block_order"] if k in sec.get("blocks", {})]
    t["sections"]["annis_selecao"] = _secao_selecao()
    t["order"].append("annis_selecao")
    return t


def _produto_selecao() -> dict:
    """A página de produto (product.json), sem preço, sem compra, sem "combina com"
    e sem recomendações. Ficam fotos, nome, tamanhos, descrição e guia de medidas."""
    t = _json_tema("templates/product.json")
    _sem_blocos(t["sections"]["main"]["blocks"], {"price", "buy-buttons"})
    fora = [k for k, s in t["sections"].items()
            if s["type"] == "product-recommendations" or "combina_com" in s.get("settings", {}).get("custom_liquid", "")]
    for k in fora:
        del t["sections"][k]
    t["order"] = [k for k in t["order"] if k not in fora]
    t["sections"]["annis_selecao"] = _secao_selecao()
    t["order"].append("annis_selecao")
    return t


def instalar() -> None:
    def ler(nome):
        return open(os.path.join(_PASTA, nome), encoding="utf-8").read()
    arquivos = {
        "snippets/annis-selecao.liquid": ler("annis-selecao.liquid"),
        "templates/collection.selecao.json": json.dumps(_colecao_selecao(), ensure_ascii=False, indent=2),
        "templates/product.selecao.json": json.dumps(_produto_selecao(), ensure_ascii=False, indent=2),
        "templates/page.selecao.liquid": ler("page.selecao.liquid"),
    }
    _erros(_g('mutation($t:ID!,$f:[OnlineStoreThemeFilesUpsertFileInput!]!){themeFilesUpsert(themeId:$t, files:$f){userErrors{filename message}}}',
              {"t": TEMA, "f": [{"filename": k, "body": {"type": "TEXT", "value": v}} for k, v in arquivos.items()]}), "themeFilesUpsert")
    print("tema:", ", ".join(arquivos))


if __name__ == "__main__":
    a = sys.argv[1:]
    acao = a[0] if a else ""
    if acao == "convidar" and len(a) >= 4:
        resto = [x for x in a[3:] if not x.startswith("--")]
        convidar(a[1], int(a[2]), resto, "PAC" if "--pac" in a else "Sedex")
    elif acao == "listar":
        listar()
    elif acao == "cancelar" and len(a) == 2:
        cancelar(a[1])
    elif acao == "processar":
        processar("--simular" in a)
    elif acao == "instalar":
        instalar()
    else:
        print(__doc__)
