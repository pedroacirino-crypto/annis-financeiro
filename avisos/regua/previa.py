"""Prévia dos e-mails da régua com os pedidos de exemplo.

    python -m avisos.regua.previa                 gera os HTML numa pasta e abre o índice
    python -m avisos.regua.previa --enviar        manda os 10 de teste para contato@annis.store
    python -m avisos.regua.previa --enviar e6     manda só um
    python -m avisos.regua.previa --selecao       sequência da influenciadora, pelo caminho real

A pasta fica fora do repositório (Code/ANNIS/regua-previa), porque é gerada.
Ajuste de texto é em textos.yaml; de layout, em blocos.py.
"""

from __future__ import annotations

import base64
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from avisos import gmail  # noqa: E402
from avisos.regua import exemplos, modelos  # noqa: E402

PASTA = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "regua-previa")


def gerar() -> str:
    os.makedirs(PASTA, exist_ok=True)
    itens = []
    for arquivo, dados in exemplos.TODOS:
        qual = arquivo.split(":")[0]
        arquivo = arquivo.replace(":", "_")
        m = modelos.montar(qual, dados)
        html = m["html"]
        for cid, png in m["imagens"]:  # no navegador não existe cid:, vira imagem embutida
            html = html.replace(f"cid:{cid}", "data:image/png;base64," + base64.b64encode(png).decode())
        with open(os.path.join(PASTA, f"{arquivo}.html"), "w", encoding="utf-8") as f:
            f.write(html)
        with open(os.path.join(PASTA, f"{arquivo}.txt"), "w", encoding="utf-8") as f:
            f.write(m["texto"])
        itens.append((arquivo, m["assunto"]))
    cartoes = "".join(
        f'<section><h2>{q} · {a}</h2><div class="par"><iframe src="{q}.html" width="640"></iframe>'
        f'<iframe src="{q}.html" width="375"></iframe></div></section>' for q, a in itens)
    indice = f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><title>Prévia da régua</title>
<style>:root{{color-scheme:light}} body{{background:#fff;font-family:Arial,sans-serif;margin:24px}}
h2{{font-size:15px;color:#68380a;margin:32px 0 10px}} .par{{display:flex;gap:24px;align-items:flex-start;flex-wrap:wrap}}
iframe{{border:1px solid #e6d5c4;height:1400px;background:#fff}}</style></head>
<body><h1 style="font-size:20px">Prévia da régua pós-compra · computador e celular</h1>{cartoes}</body></html>"""
    caminho = os.path.join(PASTA, "index.html")
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(indice)
    return caminho


def enviar(so: str | None = None, para: str = "contato@annis.store") -> None:
    for arquivo, dados in exemplos.TODOS:
        if so and arquivo != so:
            continue
        m = modelos.montar(arquivo.split(":")[0], dados)
        mid = gmail.enviar(para, "[teste] " + m["assunto"], m["html"], m["texto"], imagens=m["imagens"])
        print(arquivo, "enviado", mid)


def gerar_selecao() -> str:
    """Seleção de influenciadora (07/12/2026): monta a sequência inteira pelo
    caminho real (convite -> selecao.como_pedido -> plano -> modelos), com uma
    influenciadora fictícia, peças reais da loja e rastreio inventado. Dois
    casos: pronta entrega (Monet + Herança) e com peça sob encomenda
    (Bellagio + Monet). O prazo dos Correios é fixo, sem chamar a API."""
    import datetime as dt
    from avisos.regua import plano, selecao
    tz = plano.TZ
    enviado = dt.datetime(2026, 12, 8, 10, 0, tzinfo=tz)
    plano.prazo_correios = lambda servico, cep, postagem: postagem + dt.timedelta(days=3)
    plano.AGORA = enviado + dt.timedelta(days=60)
    dados = {"nome": "Esther Exemplo", "email": "x@x", "telefone": "11999999999", "cep": "01310100", "rua": "Avenida Paulista",
             "numero": "1000", "complemento": "ap. 12", "bairro": "Bela Vista", "cidade": "São Paulo", "uf": "SP"}
    casos = {
        "pronta": [("44055073947683", "Vestido de Jacquard Monet - Aurora", "M"), ("43946987749411", "Camisa de Algodão Herança — Rosa", "M")],
        "encomenda": [("44224484016163", "Top de Jacquard Bellagio - Azul", "P"), ("44055073947683", "Vestido de Jacquard Monet - Aurora", "M")],
    }
    pasta = os.path.join(PASTA, "selecao")
    os.makedirs(pasta, exist_ok=True)
    itens = []
    for caso, pecas in casos.items():
        c = {"id": 0, "nome": "Esther", "frete": "Sedex", "enviado_em": enviado, "dados": dados,
             "escolha": [{"variante_id": v, "titulo": t, "tamanho": tam} for v, t, tam in pecas]}
        o = selecao.como_pedido(c, selecao.variantes([v for v, _, _ in pecas]))
        dp = max(plano.dias_producao(li) for li in o["lineItems"]["nodes"])
        postado = plano.soma(enviado.date(), (dp or 1) + 2)  # postado com atraso, para mostrar o e-mail 5
        q = lambda d, h: f"{d:%Y-%m-%d}T{h}"  # noqa: E731
        sem_rastro = dict(o, rastro={})
        com_rastro = dict(o, rastro={"AA123456789BR": {"prevista": q(postado + dt.timedelta(days=3), "23:59:00"), "eventos": [
            {"codigo": "PO", "tipo": "01", "desc": "Objeto postado", "detalhe": "", "quando": q(postado, "16:00:00")},
            {"codigo": "BDE", "tipo": "01", "desc": "Objeto entregue ao destinatário", "detalhe": "",
             "quando": q(postado + dt.timedelta(days=5), "11:00:00")}]}})
        vistos = set()
        for o_ in (sem_rastro, com_rastro):
            for quando, qual, d in plano.montar_pedido(o_["name"], o_, o_, {}):
                if qual in vistos or qual in ("e0", "e4", "cancelado", "devolucao"):
                    continue
                vistos.add(qual)
                m = modelos.montar(qual, d)
                html = m["html"]
                for cid, png in m["imagens"]:
                    html = html.replace(f"cid:{cid}", "data:image/png;base64," + base64.b64encode(png).decode())
                arq = f"{caso}_{quando:%Y%m%d%H%M}_{qual}"
                with open(os.path.join(pasta, arq + ".html"), "w", encoding="utf-8") as f:
                    f.write(html)
                itens.append((arq, f"{caso} · {qual} · sai {quando:%d/%m %Hh%M}", m["assunto"]))
    itens.sort()
    import html as _html
    # Página única (iframes com srcdoc): abre sozinha, sem os arquivos ao lado.
    srcs = {q: _html.escape(open(os.path.join(pasta, q + ".html"), encoding="utf-8").read(), quote=True) for q, _, _ in itens}
    cartoes = "".join(
        f'<section><h2>{rot} · {a}</h2><div class="par"><iframe srcdoc="{srcs[q]}" width="640"></iframe>'
        f'<iframe srcdoc="{srcs[q]}" width="375"></iframe></div></section>' for q, rot, a in itens)
    indice = f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><title>Régua da influenciadora</title>
<style>:root{{color-scheme:light}} body{{background:#fff;font-family:Arial,sans-serif;margin:24px}}
h2{{font-size:15px;color:#68380a;margin:32px 0 10px}} .par{{display:flex;gap:24px;align-items:flex-start;flex-wrap:wrap}}
iframe{{border:1px solid #e6d5c4;height:1400px;background:#fff}}</style></head>
<body><h1 style="font-size:20px">Régua da influenciadora · computador e celular</h1>{cartoes}</body></html>"""
    caminho = os.path.join(pasta, "index.html")
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(indice)
    return caminho


if __name__ == "__main__":
    if "--selecao" in sys.argv:
        print(gerar_selecao())
        sys.exit()
    if "--enviar" in sys.argv:
        resto = [a for a in sys.argv[1:] if a != "--enviar"]
        enviar(resto[0] if resto else None)
    else:
        c = gerar()
        print(c)
        if "--sem-abrir" not in sys.argv:
            subprocess.run(["open", c])
