"""Aviso "Envio a partir de 12/01" no topo da descrição dos produtos, 30/12/2026.

    python campanha/envio_1201.py aplicar [--simular]
    python campanha/envio_1201.py retirar [--simular]
    python campanha/envio_1201.py status

Pedido do Pedro em 30/12: todos os produtos ativos ganham o aviso em negrito na
primeira linha: 12/01 nas peças prontas, 18/01 na Bijou e na Froufrou, 20/01 no
Loulou. As mesmas datas do checkout (Frenet, regras "Envio ...") e da régua
(etiqueta.TRAVAS_ENVIO e DATA_FIXA), para compra até 11/01. Enquanto o aviso
está no ar, sai o "Envio Imediato" de quem tem "Pronta entrega — Envio
Imediato"; a retirada devolve.

A retirada é automática às 6h de 12/01: o pg_cron do Supabase dispara o workflow
envio-1201.yml (campanha/envio_1201.sql). As marcas data-annis garantem que
"retirar" só desfaz o que "aplicar" fez, e rodar duas vezes não duplica.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from campanha.envio_1612 import _gravar, ativos  # noqa: E402

DATAS = [("loulou", "20/01"), ("bijou", "18/01"), ("froufrou", "18/01")]
MARCA = re.compile(r'<p data-annis="envio-1201">.*?</p>\s*', re.S)
IMEDIATO = re.compile(r"(pronta entrega) — Envio Imediato", re.I)
SEM_IMEDIATO = re.compile(r'<span data-annis="imediato-1201">(.*?)</span>', re.S)


def data(titulo):
    return next((d for nome, d in DATAS if nome in titulo.lower()), "12/01")


def com_aviso(p):
    h = p["descriptionHtml"]
    if MARCA.search(h):
        return h
    h = IMEDIATO.sub(r'<span data-annis="imediato-1201">\1</span>', h)
    return f'<p data-annis="envio-1201"><strong>Envio a partir de {data(p["title"])}</strong></p>\n{h}'


def sem_aviso(p):
    return SEM_IMEDIATO.sub(r"\1 — Envio Imediato", MARCA.sub("", p["descriptionHtml"]))


def _rodar(muda, simular, verbo):
    feitos = 0
    for p in ativos():
        novo = muda(p)
        if novo != p["descriptionHtml"]:
            feitos += 1
            if not simular:
                _gravar(p, novo)
    print(f"aviso {verbo} {feitos} produto(s)")


def status():
    ps = ativos()
    com = [data(p["title"]) for p in ps if MARCA.search(p["descriptionHtml"])]
    print(f"{len(com)} de {len(ps)} produtos ativos com o aviso", {d: com.count(d) for d in sorted(set(com))},
          "| Envio Imediato visível em", sum(bool(IMEDIATO.search(p["descriptionHtml"])) for p in ps))


if __name__ == "__main__":
    acao = sys.argv[1] if len(sys.argv) > 1 else "status"
    simular = "--simular" in sys.argv
    {"aplicar": lambda: _rodar(com_aviso, simular, "colocado em"),
     "retirar": lambda: _rodar(sem_aviso, simular, "retirado de"), "status": status}[acao]()
