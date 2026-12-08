"""Seleção de influenciadoras na Shopify, 07/12/2026.

    python campanha/influenciadoras.py convidar "Nome" N handle1 handle2 ... [--sedex]   (padrão PAC)
    python campanha/influenciadoras.py listar
    python campanha/influenciadoras.py cancelar <token>
    python campanha/influenciadoras.py processar [--simular]
    python campanha/influenciadoras.py instalar          modelos no tema (rodar de novo se mudar a sale ou o produto)

Pedido do Pedro (07/12): cada influenciadora recebe um link só dela com N peças
para escolher dentre uma lista definida para ela, sem preço e sem pagamento.
Ela escolhe até N, com tamanho, preenche os dados e envia (site.influ_enviar,
campanha/influenciadoras.sql). O "processar" (a cada 5 minutos, quando há
seleção esperando) confere o estoque, dá baixa nas peças pela API (desligada
por ora: BAIXA_AUTOMATICA, a baixa é à mão), faz a
etiqueta no contrato dos Correios (impressa no PDF do dia, sem nota) e avisa
no grupo do Telegram com as peças. Não vira pedido na Shopify (Pedro, 07/12: o e-mail da Shopify
mostraria valor, a Olist emitiria nota e todo histórico teria de filtrar a
tag). A régua pós-compra lê o convite processado como pedido "#INF<id>", na
versão "presente" (sem valores nem pagamento; avisos/regua/selecao.py), e o
rastreio segue pelos Correios até a entrega. Por enquanto os convites saem por
aqui; depois vira uma aba no portal (Pedro: "rodar umas 3 ou 4 aqui antes").

A página é igual à da sale, só sem preço (Pedro, 07/12): cada convite cria uma
coleção oculta com as peças dela (template collection.selecao, fora da busca e
do sitemap) e as peças abrem na página de produto do site (product.selecao).
Os dois templates são cópias dos da loja, feitas pelo "instalar", sem os blocos
de preço e de compra; o snippet annis-selecao (tema/influenciadoras) faz o resto.

Nota fiscal fica de fora da automação (Pedro, 07/12): é remessa em doação,
feita à mão na Olist, e vai dentro do pacote; a etiqueta sai sem número de nota.
Se a etiqueta automática falhar, a feita à mão no contrato é achada pelo CEP e
pelo nome (avisos/envios.py, baixa_etiquetas_manuais).
"""

import json
import os
import re
import secrets
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import novembro as nv  # noqa: E402
import nuvem  # noqa: E402
from avisos.regua import selecao  # noqa: E402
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


def convidar(nome: str, n: int, handles: list, frete: str = "PAC") -> str:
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
    colecao = _criar_colecao(handles, nome)
    with _eng().begin() as con:
        con.execute(text("insert into campanha.influ_convites (token, nome, n, pecas, frete, colecao) "
                         "values (:t, :nome, :n, cast(:p as jsonb), :f, :c)"),
                    {"t": token, "nome": nome, "n": n, "p": json.dumps(pecas, ensure_ascii=False), "f": frete, "c": colecao})
    link = _link_curto(colecao, token)
    print(f"{nome}: {n} de {len(pecas)} peças, frete {frete}\n{link}")
    return link


def _link_curto(colecao: str, token: str) -> str:
    """annis.store/esther (Pedro, 07/12: o link é o nome dela): redirecionamento
    da loja para a coleção com o token. Nome já usado ganha -2, -3..."""
    base = "/" + colecao.removeprefix("selecao-")
    caminho, k = base, 1
    while _g('query($q:String!){urlRedirects(first:1, query:$q){nodes{id}}}', {"q": f"path:{caminho}"})["urlRedirects"]["nodes"]:
        k += 1
        caminho = f"{base}-{k}"
    _erros(_g('mutation($r:UrlRedirectInput!){urlRedirectCreate(urlRedirect:$r){urlRedirect{id} userErrors{field message}}}',
              {"r": {"path": caminho, "target": "/" + LINK.format(colecao, token).split("/", 3)[3]
                                  # preview_theme_id vazio tira o navegador de prévia de outro tema (07/12:
                                  # o Chrome do Pedro abriu o "Atelier teste", que não tem a página da seleção).
                                  + "&preview_theme_id="}}), "urlRedirectCreate")
    return "https://annis.store" + caminho  # sem https o iPhone não reconhece .store como link (Pedro, 07/12)


def _criar_colecao(handles: list, nome: str) -> str:
    """Coleção manual com as peças do convite, na ordem dada, publicada na loja mas
    fora da busca e do sitemap (seo.hidden)."""
    ids = [_g('query($h:String!){productByHandle(handle:$h){id}}', {"h": h})["productByHandle"]["id"] for h in handles]
    # Endereço com o nome dela (Pedro, 07/12): selecao-esther; se já existir, -2, -3...
    # Quem protege o envio é o token (?c=), não o endereço.
    base = "selecao-" + (re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()).strip("-") or "convite")
    handle, k = base, 1
    while _g('query($h:String!){collectionByHandle(handle:$h){id}}', {"h": handle})["collectionByHandle"]:
        k += 1
        handle = f"{base}-{k}"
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


# ── seleção enviada ──────────────────────────────────────────────────────────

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


def _telegram(texto: str) -> None:
    with _eng().begin() as con:
        con.execute(text("select avisos.telegram(:t)"), {"t": texto})


# Sem pedido na Shopify (Pedro, 07/12): baixa no estoque pela API, etiqueta no
# contrato dos Correios na hora e aviso no grupo com a etiqueta. A régua lê o
# convite processado (avisos/regua/selecao.py); a nota de doação é à mão.

# Baixa no estoque pela API: desligada (Pedro, 07/12). O app ainda não tem
# write_inventory (a nova versão no Dev Dashboard pede código no e-mail da conta);
# até lá, o aviso no grupo pede a baixa à mão. Ligar = True depois de aprovar.
BAIXA_AUTOMATICA = False

_NIVEIS = '''query($ids:[ID!]!){nodes(ids:$ids){... on ProductVariant{id inventoryItem{id
  inventoryLevels(first:5){nodes{location{id} quantities(names:["available"]){quantity}}}}}}}'''
_AJUSTE = '''mutation($i:InventoryAdjustQuantitiesInput!, $k:String!){inventoryAdjustQuantities(input:$i) @idempotent(key:$k){
  inventoryAdjustmentGroup{id} userErrors{field message}}}'''


def _marcado(marca: str) -> bool:
    with _eng().connect() as con:
        return con.execute(text("select 1 from avisos.enviados where id = :i"), {"i": marca}).first() is not None


def _marcar(marca: str, tipo: str) -> None:
    with _eng().begin() as con:
        con.execute(text("insert into avisos.enviados (id, tipo) values (:i, :t) on conflict do nothing"), {"i": marca, "t": tipo})


def _baixar_estoque(c: dict) -> None:
    """Tira do disponível cada peça escolhida, uma vez por convite (marca
    influ_baixa:<id>; a chave de idempotência protege a repetição na Shopify).
    Precisa das permissões write_inventory e read_locations no app."""
    marca = f"influ_baixa:{c['id']}"
    if _marcado(marca):
        return
    conta = {}
    for i in c["escolha"]:
        conta[str(i["variante_id"])] = conta.get(str(i["variante_id"]), 0) + 1
    nos = _g(_NIVEIS, {"ids": [f"gid://shopify/ProductVariant/{v}" for v in conta]})["nodes"]
    mudancas = []
    for n in nos:
        niveis = n["inventoryItem"]["inventoryLevels"]["nodes"]
        nivel = max(niveis, key=lambda x: x["quantities"][0]["quantity"])
        mudancas.append({"inventoryItemId": n["inventoryItem"]["id"], "locationId": nivel["location"]["id"],
                         "delta": -conta[n["id"].split("/")[-1]], "changeFromQuantity": nivel["quantities"][0]["quantity"]})
    _erros(_g(_AJUSTE, {"i": {"name": "available", "reason": "promotion",
                              "referenceDocumentUri": f"annis://influenciadora/{c['id']}", "changes": mudancas},
                        "k": f"influ-baixa-{c['id']}"}), "inventoryAdjustQuantities")
    _marcar(marca, "estoque baixado")


def _etiqueta(c: dict, pedido: dict) -> str:
    """Pré-postagem no contrato, sem nota (a de doação é feita depois, à mão, e
    vai dentro do pacote). O rótulo sai no PDF do dia (avisos/envios.py), junto
    com os pedidos da loja. Devolve o código do objeto."""
    from avisos import etiqueta
    num = selecao.numero(c["id"])
    feito = etiqueta._ja_tem(num)
    if feito:
        return feito.split()[1]
    if not etiqueta.configurado():
        raise RuntimeError("etiqueta automática desligada (CORREIOS_* no workflow)")
    corpo = etiqueta.montar_prepostagem(pedido, {"numero": 0})
    for k in ("numeroNotaFiscal", "chaveNFe"):
        corpo.pop(k, None)
    corpo["observacao"] = f"Seleção {num}"
    pre = etiqueta._correios("POST", "/v1/prepostagens", json=corpo)
    # "etiqueta <código> <pré-postagem>", sem a nota: o PDF do dia imprime a
    # etiqueta sem DANFE e a baixa marca a postagem sem ir à Shopify (envios.py).
    etiqueta._anotar(num, f"{pre['codigoObjeto']} {pre['id']}")
    return pre["codigoObjeto"]


def processar(simular: bool = False) -> None:
    from avisos import danfe, etiqueta
    convites = _pegar() if not simular else _pendentes()
    for c in convites:
        num = selecao.numero(c["id"])
        try:
            disp = _disponivel([i["variante_id"] for i in c["escolha"]])
            faltam = [f"{i['titulo']} {i['tamanho']}" for i in c["escolha"] if not disp.get(str(i["variante_id"]))]
            if faltam:
                raise RuntimeError("esgotou depois da escolha: " + ", ".join(faltam))
            pedido = selecao.como_pedido(c, selecao.variantes([i["variante_id"] for i in c["escolha"]]))
            linhas = []
            for li in pedido["lineItems"]["nodes"]:
                dp = etiqueta._dias_producao(li)
                linhas.append(f"- {li['title']}{' ' + li['variantTitle'] if li['variantTitle'] else ''}"
                              f"{f' (sob encomenda, {dp} dias úteis)' if dp else ''}")
            print(f"{c['nome']} ({num}):\n" + "\n".join(linhas))
            if simular:
                corpo = etiqueta.montar_prepostagem(pedido, {"numero": 0})
                print("  etiqueta:", corpo["codigoServico"], corpo.get("prazoPostagem", "validade padrão"),
                      corpo["destinatario"]["endereco"]["cidade"], corpo["destinatario"]["endereco"]["uf"])
                continue
            pend = []
            if BAIXA_AUTOMATICA:
                try:
                    _baixar_estoque(c)
                except Exception as e:
                    pend.append(f"Estoque NÃO baixou ({str(e)[:150]}): baixar à mão na Shopify.")
            codigo = None
            try:
                codigo = _etiqueta(c, pedido)
            except Exception as e:
                pend.append(f"Etiqueta NÃO saiu ({str(e)[:150]}): fazer à mão no contrato; "
                            "a postagem é achada pelo CEP e pelo nome.")
            dp = max([etiqueta._dias_producao(li) for li in pedido["lineItems"]["nodes"]], default=0)
            with _eng().begin() as con:
                con.execute(text("update campanha.influ_convites set processado_em = now(), processando = null, pedido = :p, "
                                 "dias_producao = :dp where id = :id"), {"p": num, "dp": dp, "id": c["id"]})
            d = c["dados"]
            danfe.mensagem("\n".join([f"Seleção de influenciadora: {c['nome']} (#{num})", *linhas,
                                       f"{c['frete']} para {d['nome']}, {d['cidade']}/{d['uf']}",
                                       f"Etiqueta {codigo}: sai no PDF do dia, sem nota." if codigo else "Sem etiqueta.",
                                       "Falta: nota de remessa em doação na Olist (à mão)"
                                       + ("." if BAIXA_AUTOMATICA else " e baixa dessas peças no estoque da Shopify (à mão)."),
                                       *pend]))
            print(f"  {num}: etiqueta {codigo or '-'}" + "".join("\n  " + x for x in pend))
        except Exception as e:
            print(f"  ERRO {c['nome']}: {e}")
            if simular:
                continue
            with _eng().begin() as con:
                con.execute(text("update campanha.influ_convites set erro = :e, processando = null where id = :id"),
                            {"e": str(e)[:500], "id": c["id"]})
            _telegram(f"Seleção de influenciadora ({c['nome']}) não foi processada: {str(e)[:300]}")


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
        convidar(a[1], int(a[2]), resto, "Sedex" if "--sedex" in a else "PAC")  # PAC é o padrão (Pedro, 07/12)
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
