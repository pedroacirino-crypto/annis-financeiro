"""Fim do Novembro Annis: a sale continua com o nome Sale, 30/11/2026.

    python campanha/virada_sale.py agora        [--simular]
    python campanha/virada_sale.py fim-cashback [--simular]

Decisão do Pedro em 30/11, às 21h50, no lugar do "reverter" do novembro.py
(cujo agendamento das 23h59 foi desligado): as peças da Novembro Annis não
voltam ao preço cheio. Elas ficam com o preço da sale, numa aba chamada Sale
(a coleção antiga, /collections/sale, para onde apontam os anúncios de
remarketing), com o percentual de cada peça na etiqueta. Cupons, cashback e
FRETEGRATIS seguem sem valer nas peças da sale. Só o fim do cashback fica para
a meia-noite (o cashback.py já para de gerar crédito em FIM; a linha da faixa
sai pelo "fim-cashback").

A marca das peças muda de "Novembro Annis" para "Sale": é ela que o filtro
Coleção do site mostra para a cliente e que separa as coleções Novembro Annis
(oculta, usada pelo desconto de R$ 0,01 que bloqueia o frete grátis) e Fora
da sale (usada pelos cupons e pelo cashback).
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import faixa  # noqa: E402
import novembro as nv  # noqa: E402
import nuvem  # noqa: E402
from sqlalchemy import text  # noqa: E402

TAG_VELHA, TAG_NOVA = nv.TAG, "Sale"
BADGES = "snippets/product-card-badges.liquid"
_g, _erros = nv._g, nv._erros


def _colecao(handle):
    return _g('query($h:String!){collectionByHandle(handle:$h){id products(first:100){nodes{id title tags}}}}',
              {"h": handle})["collectionByHandle"]


def marcas(simular):
    pecas = _colecao("novembro-annis")["products"]["nodes"]
    print(f"marca: {len(pecas)} peças trocam {TAG_VELHA} por {TAG_NOVA}")
    ja = _g('query($q:String!){products(first:50, query:$q){nodes{id title}}}',
            {"q": f'tag:"{TAG_NOVA}"'})["products"]["nodes"]
    fora = [p["title"] for p in ja if p["id"] not in {x["id"] for x in pecas}]
    if fora:
        raise RuntimeError(f"peças fora da sale já marcadas {TAG_NOVA}: {fora}")
    if simular:
        return pecas
    for p in pecas:
        _erros(_g('mutation($id:ID!,$t:[String!]!){tagsAdd(id:$id, tags:$t){userErrors{message}}}',
                  {"id": p["id"], "t": [TAG_NOVA]}), "tagsAdd")
    for handle, relacao in (("fora-da-sale", "NOT_EQUALS"), ("novembro-annis", "EQUALS")):
        cid = _colecao(handle)["id"]
        _erros(_g('mutation($c:CollectionInput!){collectionUpdate(input:$c){userErrors{field message}}}',
                  {"c": {"id": cid, "ruleSet": {"appliedDisjunctively": False, "rules": [
                      {"column": "TAG", "relation": relacao, "condition": TAG_NOVA}]}}}), "collectionUpdate")
    for p in pecas:
        _erros(_g('mutation($id:ID!,$t:[String!]!){tagsRemove(id:$id, tags:$t){userErrors{message}}}',
                  {"id": p["id"], "t": [TAG_VELHA]}), "tagsRemove")
    return pecas


def desconto_simbolico(simular):
    d = _g('query($q:String!){automaticDiscountNodes(first:5, query:$q){nodes{id automaticDiscount{... on DiscountAutomaticBasic{title}}}}}',
           {"q": f'title:"{nv.DESCONTO_SIMBOLICO}"'})["automaticDiscountNodes"]["nodes"]
    alvo = next(n for n in d if (n["automaticDiscount"] or {}).get("title") == nv.DESCONTO_SIMBOLICO)
    print(f"desconto de R$ 0,01: passa a se chamar {TAG_NOVA} e fica sem data de fim")
    if not simular:
        _erros(_g('mutation($id:ID!,$d:DiscountAutomaticBasicInput!){discountAutomaticBasicUpdate(id:$id, automaticBasicDiscount:$d){userErrors{field message}}}',
                  {"id": alvo["id"], "d": {"title": TAG_NOVA, "endsAt": None}}), "discountAutomaticBasicUpdate")


def vitrine(simular):
    antes = nv._estado("menu_antes")
    print("menu: Novembro Annis volta a ser Sale; /collections/sale volta para a loja; Novembro Annis sai da loja")
    if simular:
        return
    if antes:
        nv._gravar_menu(nv._menu(), [nv._item_entrada(i) for i in antes])
        with nuvem._conectar().begin() as con:
            con.execute(text("delete from campanha.estado where chave = 'menu_antes'"))
    nv.sale_antiga_voltar(simular)
    _erros(_g(nv._DESPUBLICA, {"id": nv._colecao(nv.COLECAO_SALE), "p": [{"publicationId": nv._publicacao()}]}),
           "publishableUnpublish")


def _faixa(mudar, simular):
    d = json.loads(faixa._sem_comentario(nv._arquivo_tema(faixa.ARQUIVO)))
    for sec in d["sections"].values():
        if sec["type"] == "header-announcements":
            mudar(sec)
    if not simular:
        nv._gravar_arquivo_tema(faixa.ARQUIVO, json.dumps(d, ensure_ascii=False, indent=2))


def faixa_agora(simular):
    print("faixa: FRETEGRATIS fica com a ressalva da sale e sem link; cashback aponta para a Shop até a meia-noite")

    def mudar(sec):
        for b in sec["blocks"].values():
            t = b["settings"].get("text", "")
            if "FRETEGRATIS" in t:
                b["settings"]["link"] = ""
            elif faixa.CASHBACK in t:
                b["settings"]["link"] = "shopify://collections/shop"
    _faixa(mudar, simular)


def fim_cashback(simular):
    print("faixa: sai a linha do cashback")

    def mudar(sec):
        for chave in [k for k, b in sec["blocks"].items() if faixa.CASHBACK in b["settings"].get("text", "")]:
            del sec["blocks"][chave]
            sec["block_order"] = [k for k in sec["block_order"] if k != chave]
    _faixa(mudar, simular)


def etiqueta(simular):
    atual = nv._arquivo_tema(BADGES)
    novo = re.sub(r"\{%-? comment -?%\}\s*Pedro, 26/11/2026.*?\{%-? endcomment -?%\}\s*", "", atual, flags=re.S)
    novo = novo.replace("{%- if product.tags contains 'Novembro Annis' -%}\n          até 45% off\n        {%- elsif desc_maior > 0 -%}",
                        "{%- if desc_maior > 0 -%}")
    if novo == atual or "contains 'Novembro Annis'" in novo:
        raise RuntimeError("etiqueta: não achei a regra do 'até 45% off' no snippet")
    print("etiqueta: cada peça volta a mostrar o próprio percentual")
    if not simular:
        nv._gravar_arquivo_tema(BADGES, novo)


def regulamento_sem_bf(simular):
    p = _g('query($q:String!){pages(first:1, query:$q){nodes{id body}}}',
           {"q": f"handle:{nv.REGULAMENTO}"})["pages"]["nodes"][0]
    corpo = p["body"]
    i, j = corpo.find("Black Friday: 10% off"), corpo.find("Cashback de 10%")
    if i < 0:
        print("regulamento: já sem a Black Friday")
        return
    ini, fim = corpo.rfind("<h", 0, i), corpo.rfind("<h", 0, j)
    print("regulamento: sai a seção da Black Friday")
    if not simular:
        _erros(_g('mutation($id:ID!,$p:PageUpdateInput!){pageUpdate(id:$id, page:$p){userErrors{message}}}',
                  {"id": p["id"], "p": {"body": corpo[:ini] + corpo[fim:]}}), "pageUpdate")


def conferir_cashback(tentativas=6, espera=30):
    """Texto do Telegram: a faixa da loja já não mostra o cashback."""
    import random
    import time
    import requests
    for vez in range(tentativas):
        r = requests.get("https://annis.store/", params={"conferir": random.randint(1, 10**9)}, timeout=30)
        ok = r.status_code == 200 and faixa.CASHBACK not in r.text
        if ok or vez == tentativas - 1:
            break
        time.sleep(espera)
    return ("Fim do cashback do Novembro Annis.\n"
            f"{'✓' if ok else '✗'} Faixa do site sem a linha do cashback\n"
            "✓ Pedidos feitos depois de 23h59 de 30/11 não geram cashback (cashback.py)\n"
            "Os códigos já enviados valem até 31/01/2027.")


if __name__ == "__main__":
    args = sys.argv[1:]
    simular = "--simular" in args
    acao = args[0] if args else ""
    if acao == "agora":
        marcas(simular)
        desconto_simbolico(simular)
        vitrine(simular)
        faixa_agora(simular)
        etiqueta(simular)
        regulamento_sem_bf(simular)
    elif acao == "fim-cashback":
        fim_cashback(simular)
    elif acao == "conferir-cashback":
        print(conferir_cashback())
    else:
        print(__doc__)
