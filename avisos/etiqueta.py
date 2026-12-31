"""Etiqueta dos Correios automática, 09/10/2026.

Depois que a nota do pedido é autorizada (avisos/danfe.py), este módulo:
  1. cria a pré-postagem na API dos Correios, no contrato da Annis, com o
     serviço que a cliente escolheu no checkout (PAC ou SEDEX), o endereço do
     pedido e o número e a chave da nota;
  2. salva a etiqueta em PDF na pasta do pedido no Drive (avisos/drive.py).
O PDF do dia com todas as etiquetas e notas, e o rastreio na Shopify (sem
e-mail para a cliente, por enquanto), ficam com avisos/envios.py, às 12h.

Nada de entrega passa pela Olist: dela só vem a nota, que já é lida para a
DANFE. A pré-postagem não cobra nada; o frete só é faturado quando o pacote é
postado, e a pré-postagem expira sozinha se não for (14 dias, padrão).

Rodar duas vezes não duplica: o pedido com etiqueta fica anotado como
"etq:<número do pedido>" em avisos.enviados, com o código do objeto.

    python avisos/etiqueta.py 1146             cria a etiqueta do pedido #1146
    python avisos/etiqueta.py 1146 --simular   só mostra o que seria enviado

Variáveis: CORREIOS_USUARIO (CNPJ, só números), CORREIOS_CODIGO_ACESSO (o
código de 40 caracteres do portal CWS, não a senha do Meu Correios),
CORREIOS_CARTAO (cartão de postagem 0079350682), CORREIOS_AMBIENTE (hom ou
prod; o código da Annis só vale em prod, o ambiente de teste pede outro
login), CORREIOS_SERVICO_PAC e CORREIOS_SERVICO_SEDEX (03298 e 03220,
conferidos no contrato em 09/10/2026), OLIST_TOKEN, SUPABASE_URL_BANCO, TELEGRAM_*.
"""

import base64
import datetime as dt
import math
import os
import re
import sys
import tempfile
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import shopify_client  # noqa: E402  (carrega o .env)

CONTRATO = "9912705946"

# Remetente igual ao das etiquetas que a loja já gera no Meu Correios.
REMETENTE = {
    "nome": "ANNIS",
    "cpfCnpj": "58859303000144",
    "email": "contato@annis.store",
    "endereco": {
        "cep": "86050450", "logradouro": "Rua João Wyclif", "numero": "111",
        "complemento": "sala 1005", "bairro": "Gleba Fazenda Palhano",
        "cidade": "Londrina", "uf": "PR",
    },
}

# Embalagem e peso: a caixa é a que a loja usa no Meu Correios. Em todas as
# 21 vendas postadas pelo contrato de 28/09 a 05/10/2026 foi caixa de
# 10 x 34 x 45 cm, com 1 ou 3 peças (lido da API em 09/10); envelope só nas
# devoluções. O peso informado lá era "1", que a API guarda em gramas; o
# Pedro confirmou que é 1 kg (09/10). A agência pesa de novo na postagem.
EMBALAGEM = {
    "altura_cm": 10,
    "largura_cm": 34,
    "comprimento_cm": 45,
    "peso_caixa_g": 1000,
    "peso_por_peca_g": 0,
}
EMBALAGEM_TESTE = EMBALAGEM

# Peças feitas depois do pedido. Loulou: a etiqueta fica para quando a peça
# ficar pronta, à mão, senão a cliente recebe o rastreio semanas antes do
# envio (decisão do Pedro, 09/10/2026). Bolsa: produção de uns 10 dias, segue
# automática, mas com 30 dias de validade em vez dos 14 padrão dos Correios.
# Peça sob encomenda por SKU (ENC13-..., Bellagio) ou com "produzida em até N
# dias úteis" na descrição: validade de produção + folga (_validade). A do
# Bellagio venceu com 14 dias antes de a peça ficar pronta (#1185, 04/12/2026).
SO_A_MAO = ("loulou",)
# Bolsas a pronta entrega desde 13/12/2026 (Pedro): o SKU continua ENC10-,
# igual ao código na Olist, mas não há mais produção. Vale para pedido feito a
# partir de 10/12 (início da trava de 16/12); o de antes segue com o prazo de
# produção prometido (#1207 virou "atrasado" e recebeu o e-mail de atraso, 13/12).
# Lido também pela régua (plano.py) e por avisos.status_pedidos.
# Relicário Vinho PP e P (ENC8-) em estoque desde 19/12/2026 (Pedro): pronta
# entrega para compra a partir de 19/12; o #1214 (09/12) segue com a produção.
# Bijou e Froufrou voltaram a ser sob encomenda, 10 dias úteis (Pedro, 22/12/2026).
# Bellagio (ENC13-) em estoque: pronta entrega para compra a partir de 22/12/2026 (Pedro).
SKU_PRONTA = re.compile(r"ENC10-RELIQUIA-|ENC8-RELICARIO-VINHO-|ENC13-BELLAGIO-", re.I)
BOLSAS_PRONTAS_DESDE = dt.date(2026, 12, 10)
PRONTAS_DESDE = [(re.compile(r"ENC10-RELIQUIA-", re.I), BOLSAS_PRONTAS_DESDE),
                 (re.compile(r"ENC8-RELICARIO-VINHO-", re.I), dt.date(2026, 12, 19)),
                 (re.compile(r"ENC13-BELLAGIO-", re.I), dt.date(2026, 12, 22))]


def sku_pronto(sku: str, compra: dt.date = None) -> bool:
    """SKU ENC que deixou de ter produção, para compra a partir da data de cada um."""
    compra = compra or dt.date.today()
    return any(p.match(sku or "") and compra >= d for p, d in PRONTAS_DESDE)
# Sob encomenda com data fixa de postagem: (regex do SKU, compra desde, compra
# até, postar em). Os dias de produção viram os dias úteis entre a compra e a
# data, mesmo que a descrição diga outro prazo. Lido também por plano.py e
# espelhado em avisos.status_pedidos. Pedro, 30/12/2026: compra até 11/01, bolsas
# em 18/01 e Loulou em 20/01; de 12/01 em diante voltam os 10 e 15 dias úteis.
DATA_FIXA = [(re.compile(r"ENC10-(BIJOU|FROUFROU)-", re.I), dt.date(2026, 12, 30), dt.date(2027, 1, 11), dt.date(2027, 1, 18)),
             (re.compile(r"ENC15-LOULOU-", re.I), dt.date(2026, 12, 30), dt.date(2027, 1, 11), dt.date(2027, 1, 20))]
# Trava de envio: (compra desde, nada posta antes de). Lida também pela régua
# (plano.py) e espelhada em avisos.status_pedidos; no checkout são as regras
# "Envio 12/01 ..." da Frenet. A de 12/01/2027 é pedido do Pedro, 30/12/2026.
TRAVAS_ENVIO = [(dt.date(2026, 12, 10), dt.date(2026, 12, 16)),
                (dt.date(2026, 12, 30), dt.date(2027, 1, 12))]


def piso_postagem(compra: dt.date):
    """Data antes da qual um pedido feito em `compra` não posta, ou None."""
    return max((piso for desde, piso in TRAVAS_ENVIO if desde <= compra < piso), default=None)


VALIDADE_DIAS = {"bolsa": 30}
FOLGA_DIAS = 10

URLS = {"hom": "https://apihom.correios.com.br", "prod": "https://api.correios.com.br"}


def configurado() -> bool:
    """Credenciais presentes e, em produção, embalagem com medidas reais. Sem
    isso a rotina da nota nem tenta: senão cada nota viraria aviso de erro."""
    if not all(os.environ.get(k) for k in ("CORREIOS_USUARIO", "CORREIOS_CODIGO_ACESSO", "CORREIOS_CARTAO")):
        return False
    # Interruptor: a variável CORREIOS_AMBIENTE do GitHub fica "desligado" até o
    # Pedro dar o ok, para não sair etiqueta em dobro com a feita à mão.
    if _ambiente() not in URLS:
        return False
    return _ambiente() != "prod" or all(v is not None for v in EMBALAGEM.values())


def _ambiente() -> str:
    return os.environ.get("CORREIOS_AMBIENTE", "hom").strip().lower()


def _embalagem() -> dict:
    if all(v is not None for v in EMBALAGEM.values()):
        return EMBALAGEM
    if _ambiente() == "prod":
        raise RuntimeError("Embalagem sem medidas e peso: preencher EMBALAGEM em avisos/etiqueta.py")
    return EMBALAGEM_TESTE


# ── Correios ────────────────────────────────────────────────────────────────

_token = {"valor": None, "ate": 0.0}


def _token_correios() -> str:
    if _token["valor"] and time.time() < _token["ate"]:
        return _token["valor"]
    r = requests.post(
        URLS[_ambiente()] + "/token/v1/autentica/cartaopostagem",
        auth=(os.environ["CORREIOS_USUARIO"], os.environ["CORREIOS_CODIGO_ACESSO"]),
        json={"numero": os.environ["CORREIOS_CARTAO"], "contrato": CONTRATO}, timeout=30)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Correios token: HTTP {r.status_code} {r.text[:300]}")
    _token["valor"] = r.json()["token"]
    _token["ate"] = time.time() + 50 * 60  # o token vale um dia; renova antes por garantia
    return _token["valor"]


def _correios(metodo: str, caminho: str, **kw) -> dict:
    r = requests.request(metodo, URLS[_ambiente()] + "/prepostagem" + caminho, timeout=60,
                         headers={"Authorization": "Bearer " + _token_correios()}, **kw)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Correios {caminho}: HTTP {r.status_code} {r.text[:400]}")
    return r.json() if r.content else {}


def _so_digitos(t) -> str:
    return re.sub(r"\D", "", t or "")


def _corta(t, n) -> str:
    return (t or "").strip()[:n]


def separar_endereco(a: dict) -> dict:
    """A Shopify guarda "Rua, número" no address1 e "complemento, bairro" no
    address2 (é assim que o checkout da Annis monta). Os Correios querem cada
    parte num campo."""
    a1 = (a.get("address1") or "").strip()
    logradouro, _, numero = a1.rpartition(",")
    if not logradouro:
        logradouro, numero = a1, "S/N"
    a2 = (a.get("address2") or "").strip()
    complemento, _, bairro = a2.rpartition(",")
    if not bairro:
        complemento, bairro = "", a2
    return {
        "cep": _so_digitos(a.get("zip")),
        "logradouro": _corta(logradouro, 50),
        "numero": _corta(numero, 10) or "S/N",
        "complemento": _corta(complemento, 30),
        "bairro": _corta(bairro, 30) or "Centro",
        "cidade": _corta(a.get("city"), 30),
        "uf": (a.get("provinceCode") or "").strip().upper()[:2],
    }


def _celular(fone) -> dict:
    d = _so_digitos(fone)
    if d.startswith("55") and len(d) > 11:
        d = d[2:]
    if len(d) == 11:
        return {"dddCelular": d[:2], "celular": d[2:]}
    if len(d) == 10:
        return {"dddTelefone": d[:2], "telefone": d[2:]}
    return {}


def _servico(titulo: str) -> str:
    t = (titulo or "").upper()
    if "SEDEX" in t:
        return os.environ.get("CORREIOS_SERVICO_SEDEX", "03220")
    # Jadlog vem da Frenet enquanto ela não some da cotação; o Pedro decidiu
    # (12/10/2026) postar esses pedidos por PAC, que tem prazo parecido.
    if "PAC" in t or "JADLOG" in t:
        return os.environ.get("CORREIOS_SERVICO_PAC", "03298")
    raise RuntimeError(f"frete '{titulo}' não é PAC nem SEDEX")


def _dias_producao(item) -> int:
    """Dias úteis de produção: o maior entre a descrição e o SKU ENC<n>-, a
    mesma leitura de avisos/regua/plano.py e avisos.status_pedidos."""
    h = ((item.get("product") or {}).get("descriptionHtml") or "")
    t = re.sub(r"<[^>]+>", " ", h).replace("&nbsp;", " ").replace("\xa0", " ")
    m = re.search(r"produ[^.]{0,80}?([0-9]+)\s*dias?\s+úteis", t, re.I)
    sku = item.get("sku") or ""
    s = None if sku_pronto(sku) else re.match(r"ENC([0-9]+)-", sku, re.I)
    return max(int(m.group(1)) if m else 0, int(s.group(1)) if s else 0)


def _validade(itens) -> dict:
    """Data limite de postagem maior quando o pedido tem peça com produção.
    Dias úteis viram corridos (x 7/5) e ganham a folga, para feriado e atraso."""
    titulos = " ".join(i["title"] for i in itens).lower()
    dias = max([d for p, d in VALIDADE_DIAS.items() if p in titulos], default=0)
    producao = max([_dias_producao(i) for i in itens], default=0)
    if producao:
        dias = max(dias, math.ceil(producao * 7 / 5) + FOLGA_DIAS)
    hoje = dt.date.today()
    for sku, desde, ate, postar in DATA_FIXA:
        if desde <= hoje <= ate and any(sku.match(i.get("sku") or "") for i in itens):
            dias = max(dias, (postar - hoje).days + FOLGA_DIAS)
    # Etiqueta criada durante a trava: os 14 dias padrão venceriam em cima do envio.
    piso = piso_postagem(hoje)
    if piso:
        dias = max(dias, 14, (piso - hoje).days + FOLGA_DIAS)
    if not dias:
        return {}  # padrão dos Correios: criação + 14 dias
    return {"prazoPostagem": (dt.date.today() + dt.timedelta(days=dias)).strftime("%d/%m/%Y")}


def so_a_mao(pedido: dict) -> bool:
    titulos = " ".join(i["title"] for i in pedido["lineItems"]["nodes"]).lower()
    return any(p in titulos for p in SO_A_MAO)


def montar_prepostagem(pedido: dict, nota: dict) -> dict:
    a = pedido["shippingAddress"]
    itens = pedido["lineItems"]["nodes"]
    pecas = sum(int(i["quantity"]) for i in itens)
    e = _embalagem()
    nome = _corta(a.get("name") or pedido.get("customer", {}).get("displayName"), 50)
    return {
        "remetente": REMETENTE,
        "destinatario": {
            "nome": nome,
            "email": _corta(pedido.get("email"), 255),
            **_celular(a.get("phone") or pedido.get("phone")),
            "endereco": separar_endereco(a),
        },
        "codigoServico": _servico(pedido["shippingLines"]["nodes"][0]["title"]),
        "numeroNotaFiscal": str(int(nota["numero"])),
        "chaveNFe": _so_digitos(nota.get("chave_acesso")),
        "itensDeclaracaoConteudo": [
            {"conteudo": _corta(i["title"], 60), "quantidade": str(i["quantity"]),
             "valor": f"{float(i['originalUnitPriceSet']['shopMoney']['amount']):.2f}"}
            for i in itens
        ],
        "pesoInformado": str(e["peso_caixa_g"] + e["peso_por_peca_g"] * pecas),
        "codigoFormatoObjetoInformado": "2",
        "alturaInformada": str(e["altura_cm"]),
        "larguraInformada": str(e["largura_cm"]),
        "comprimentoInformado": str(e["comprimento_cm"]),
        "cienteObjetoNaoProibido": "1",
        "modalidadePagamento": "2",  # à faturar, como no contrato
        "emiteDCe": "N",
        **_validade(itens),
        "observacao": f"Pedido {pedido['name']}",
        "pedidoExternoOrigem": pedido["name"].lstrip("#"),
    }


def _esperar_prepostado(id_prepostagem: str) -> None:
    """A pré-postagem nasce "Pendente" (7) e vira "Pré-postado" (2) em alguns
    segundos; rótulo pedido antes disso nunca sai (PPN-288, testado em 09/10)."""
    for _ in range(24):
        itens = _correios("GET", "/v2/prepostagens", params={"id": id_prepostagem}).get("itens") or [{}]
        if itens[0].get("statusAtual") == 2:
            return
        time.sleep(5)
    raise RuntimeError(f"Correios: pré-postagem {id_prepostagem} não saiu de Pendente em 2 minutos")


def etiqueta_pdf(id_prepostagem: str, destino: str) -> None:
    """Pede o rótulo (assíncrono) e espera ficar pronto, até 2 minutos."""
    _esperar_prepostado(id_prepostagem)
    recibo = _correios("POST", "/v1/prepostagens/rotulo/assincrono/pdf", json={
        "idsPrePostagem": [id_prepostagem], "numeroCartaoPostagem": os.environ["CORREIOS_CARTAO"],
        "tipoRotulo": "P", "formatoRotulo": "ET", "imprimeRemetente": "S", "layoutImpressao": "PADRAO",
    })["idRecibo"]
    for _ in range(24):
        time.sleep(5)
        # Enquanto não fica pronto, a resposta vem só com "mensagem".
        r = _correios("GET", f"/v1/prepostagens/rotulo/download/assincrono/{recibo}")
        if r.get("dados"):
            with open(destino, "wb") as f:
                f.write(base64.b64decode(r["dados"]))
            return
    raise RuntimeError(f"Correios: rótulo do recibo {recibo} não ficou pronto em 2 minutos")


# ── Shopify ─────────────────────────────────────────────────────────────────

_PEDIDO = """query($q: String!) { orders(first: 1, query: $q) { nodes {
  id name createdAt email phone displayFulfillmentStatus
  customer { displayName }
  shippingAddress { name address1 address2 city provinceCode zip phone }
  shippingLines(first: 1) { nodes { title } }
  lineItems(first: 50) { nodes { title sku quantity originalUnitPriceSet { shopMoney { amount } }
                                 product { descriptionHtml } } }
} } }"""

# Ler e criar envio exige a permissão de pedidos de envio no app da Shopify
# (read/write_merchant_managed_fulfillment_orders), separada do resto.
_A_ENVIAR = """query($id: ID!) { order(id: $id) { fulfillmentOrders(first: 10) { nodes { id status } } } }"""

_ENVIO = """mutation($f: FulfillmentInput!) { fulfillmentCreate(fulfillment: $f) {
  fulfillment { id status } userErrors { field message } } }"""


def pedido_shopify(numero: str) -> dict:
    nos = shopify_client._graphql(_PEDIDO, {"q": f"name:#{numero}"})["orders"]["nodes"]
    if not nos:
        raise RuntimeError(f"pedido #{numero} não encontrado na Shopify")
    return nos[0]


def rastreio_na_shopify(pedido: dict, codigo: str) -> None:
    ordens = shopify_client._graphql(_A_ENVIAR, {"id": pedido["id"]})["order"]["fulfillmentOrders"]["nodes"]
    abertos = [f["id"] for f in ordens if f["status"] in ("OPEN", "IN_PROGRESS")]
    if not abertos:
        return  # já foi marcado como enviado à mão
    r = shopify_client._graphql(_ENVIO, {"f": {
        "lineItemsByFulfillmentOrder": [{"fulfillmentOrderId": i} for i in abertos],
        # Sem e-mail para a cliente até existir a jornada pós-compra (Pedro, 09/10/2026).
        "notifyCustomer": False,
        "trackingInfo": {"company": "Correios", "number": codigo,
                         "url": f"https://rastreamento.correios.com.br/app/index.php?objeto={codigo}"},
    }})["fulfillmentCreate"]
    if r["userErrors"]:
        raise RuntimeError(f"Shopify: {r['userErrors']}")


# ── Estado e fluxo ──────────────────────────────────────────────────────────

def _ja_tem(numero: str):
    import nuvem
    from sqlalchemy import text
    with nuvem._conectar().connect() as con:
        row = con.execute(text("select tipo from avisos.enviados where id = :id"),
                          {"id": f"etq:{numero}"}).fetchone()
    return row[0] if row else None


def _anotar(numero: str, codigo: str) -> None:
    import nuvem
    from sqlalchemy import text
    with nuvem._conectar().begin() as con:
        con.execute(text("insert into avisos.enviados (id, tipo) values (:id, :tipo) on conflict do nothing"),
                    {"id": f"etq:{numero}", "tipo": f"etiqueta {codigo}"})


def nota_do_pedido(numero: str, dias: int = 7) -> dict:
    """Nota autorizada do pedido, com a chave (a pesquisa da Olist não traz)."""
    from avisos import danfe
    for n in danfe.notas_recentes(dias=dias):
        if str(n.get("numero_ecommerce") or "") == numero and int(n["situacao"]) in danfe.AUTORIZADAS:
            completa = danfe.olist("nota.fiscal.obter", id=n["id"])["nota_fiscal"]
            n["chave_acesso"] = completa.get("chave_acesso")
            return n
    raise RuntimeError(f"pedido #{numero} sem nota autorizada na Olist")


def processar(numero: str, nota: dict = None, simular: bool = False) -> str:
    """Faz a etiqueta de um pedido. Devolve o código do objeto."""
    numero = str(numero).lstrip("#")
    if not simular:
        feito = _ja_tem(numero)
        if feito:
            return feito.split()[1] if len(feito.split()) > 1 else feito
    pedido = pedido_shopify(numero)
    if so_a_mao(pedido) and not simular:
        _anotar(numero, "manual")  # o resumo do pedido no grupo avisa (danfe.py)
        return "manual"
    nota = nota or nota_do_pedido(numero)
    if not nota.get("chave_acesso"):
        from avisos import danfe
        nota["chave_acesso"] = danfe.olist("nota.fiscal.obter", id=nota["id"])["nota_fiscal"].get("chave_acesso")
    corpo = montar_prepostagem(pedido, nota)
    if simular:
        import json
        print(json.dumps(corpo, ensure_ascii=False, indent=2))
        return ""

    pre = _correios("POST", "/v1/prepostagens", json=corpo)
    codigo = pre["codigoObjeto"]
    # Anotado antes do resto: o PDF pode ser refeito, a pré-postagem não. O PDF
    # do dia (avisos/envios.py) lê daqui o id da pré-postagem e o da nota.
    _anotar(numero, f"{codigo} {pre['id']} {nota['id']}")

    from avisos import drive
    if drive.configurado():
        with tempfile.TemporaryDirectory() as pasta:
            nome = f"Etiqueta {codigo}.pdf"
            arquivo = os.path.join(pasta, nome)
            etiqueta_pdf(pre["id"], arquivo)
            if not nota.get("cpf"):
                from avisos import danfe
                nota["cpf"] = danfe.olist("nota.fiscal.obter", id=nota["id"])["nota_fiscal"]["cliente"].get("cpf_cnpj")
            drive.salvar(drive.pasta_do_pedido(nota.get("nome"), nota.get("cpf"), numero, nota.get("data_emissao")),
                         nome, arquivo)
    return codigo

def refazer(numero: str) -> str:
    """Etiqueta nova para pedido cuja pré-postagem venceu ou vai vencer antes
    da postagem, 04/12/2026. Tira as marcas da etiqueta velha (etq, pdfdia e
    baixa) para a nova entrar no PDF do próximo dia útil e na baixa. A velha
    não é cancelada: sem postagem ela não é cobrada e expira sozinha; não usar
    a impressa antes."""
    import nuvem
    from sqlalchemy import text
    numero = str(numero).lstrip("#")
    velha = _ja_tem(numero)
    with nuvem._conectar().begin() as con:
        con.execute(text("delete from avisos.enviados where id = any(:ids)"),
                    {"ids": [f"etq:{numero}", f"pdfdia:{numero}", f"baixa:{numero}"]})
    try:
        codigo = processar(numero, nota=nota_do_pedido(numero, dias=60))
    except Exception:
        if velha:  # devolve a marca velha para não perder o rastro
            with nuvem._conectar().begin() as con:
                con.execute(text("insert into avisos.enviados (id, tipo) values (:id, :t) on conflict do nothing"),
                            {"id": f"etq:{numero}", "t": velha})
        raise
    from avisos import danfe
    danfe.mensagem(f"Etiqueta nova do pedido #{numero}: {codigo}. "
                   + (f"A {velha.split()[1]} não vale mais; " if velha and len(velha.split()) > 1 else "")
                   + "a nova entra no PDF do próximo dia útil.")
    return codigo


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit("uso: python avisos/etiqueta.py <número do pedido> [--simular | --refazer]")
    if "--refazer" in sys.argv:
        for n in args:
            print(n, refazer(n))
    else:
        print(processar(args[0], simular="--simular" in sys.argv))
