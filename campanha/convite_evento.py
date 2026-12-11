"""Convite por e-mail para o estande no Mercado do Bem, 12 e 13/12/2026 (Pedro, 06/12).

Quem recebe: a base de e-mail (campanha/divulgacao.py lista) com endereço no
estado de SP ou sem endereço; quem mora em outro estado não tem como ir ao
estande e ficaria só desgastando a lista (Pedro escolheu o estado inteiro).

  c1  convite, domingo 06/12 às 19h
  c2  lembrete "é amanhã", sexta 11/12 às 19h, para quem recebeu o c1

Textos em avisos/regua/textos.yaml (seção convite_evento). Só sai com
aprovado: true e dentro da janela; nunca duas vezes para a mesma pessoa
(avisos.enviados, "conv:<qual>:<email>"). O link de sair e o pixel são os da
divulgação (campanha.divulgacao_envios, grupo "convite").

    python campanha/convite_evento.py previa [c1|c2]    manda para contato@annis.store
    python campanha/convite_evento.py enviar c1 [--simular]
    python campanha/convite_evento.py quem               conta quem recebe
"""

import os
import re
import secrets
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import nuvem  # noqa: E402
from avisos import gmail  # noqa: E402
from avisos.regua import blocos as B  # noqa: E402
from avisos.regua import modelos, motor  # noqa: E402
from campanha import cashback_emails as CE  # noqa: E402
from campanha import divulgacao as DV  # noqa: E402
from campanha import evento as EV  # noqa: E402
from sqlalchemy import text  # noqa: E402

BRT = timezone(timedelta(hours=-3))
JANELA = {
    "c1": (datetime(2026, 12, 6, 12, 0, tzinfo=BRT), datetime(2026, 12, 8, 0, 0, tzinfo=BRT)),
    "c2": (datetime(2026, 12, 11, 12, 0, tzinfo=BRT), datetime(2026, 12, 12, 12, 0, tzinfo=BRT)),
}
ESTADO = "SP"

_CLIENTES = """query($c:String){customers(first:250, after:$c){pageInfo{hasNextPage endCursor}
  nodes{defaultEmailAddress{emailAddress} defaultAddress{provinceCode}}}}"""


def _de_sp() -> set:
    """E-mails com endereço no estado de SP ou sem endereço nenhum."""
    saida, c = set(), None
    while True:
        d = DV._g(_CLIENTES, {"c": c})["customers"]
        for x in d["nodes"]:
            e = (x["defaultEmailAddress"] or {}).get("emailAddress")
            uf = (x["defaultAddress"] or {}).get("provinceCode")
            if e and (uf == ESTADO or not uf):
                saida.add(e.strip().lower())
        if not d["pageInfo"]["hasNextPage"]:
            return saida
        c = d["pageInfo"]["endCursor"]


def fila(qual: str) -> list:
    sp = _de_sp()
    with nuvem._conectar().connect() as con:
        ja = {r[0] for r in con.execute(text("select id from avisos.enviados where id like 'conv:%'"))}
    pessoas = [p for p in DV.lista() if p["email"] in sp]
    if qual == "c2":
        pessoas = [p for p in pessoas if f"conv:c1:{p['email']}" in ja]
    return [p for p in pessoas if f"conv:{qual}:{p['email']}" not in ja]


def _bloco(rotulo: str, linhas: list) -> str:
    return CE._regras(rotulo, linhas)


# Cores do cartaz do evento (Pedro, 06/12: o convite tem que ser o banner do evento,
# não parecer com os outros e-mails). Troca as cores da régua pelas do cartaz.
PAPEL, VERMELHO, PRETO, LINHA_CARTAZ = "#ebe3d0", "#b4323b", "#161412", "#cfc2aa"


def _cores_do_cartaz(html: str) -> str:
    for velho, novo in ((B.CREME, PAPEL), (B.FUNDO, PAPEL), (B.MARROM, PRETO), (B.LINHA, LINHA_CARTAZ), (B.TINTA, PRETO)):
        html = html.replace(velho, novo).replace(velho.upper(), novo)
    return html


def montar(qual: str, nome: str, novas: list = None) -> dict:
    """O cartaz 4x5 do evento abre o e-mail (já traz data, horários e endereço);
    embaixo, o convite curto, o que a pessoa ganha no estande e o mapa."""
    T = modelos.textos()
    g, d = T["geral"], T["convite_evento"]
    t = modelos._preencher(d[qual], {"virgula_nome": f", {nome}" if nome else ""})
    # Sem a faixa do topo (Pedro, 06/12: ficava feia sobre o banner); o e-mail abre direto no banner.
    linhas = [DV._foto_abertura({"img": d["cartaz"], "link": d["mapa"], "alt": "Annis em SP no Mercado do Bem, 12 e 13 de dezembro"}),
              B.texto(t["texto"], t["eyebrow"], t["titulo"]),
              _bloco(d["rotulo_estande"], d["estande"]),
              # CTA principal no vermelho do cartaz; o do site vira botão vazado, maior que o link de antes (Pedro, 06/12).
              B.botao(d["botao_mapa"], d["mapa"]).replace(B.MARROM, VERMELHO).replace(B.CREME, PAPEL),
              B._sec(B._botao(d["botao_novas"], d["link_novas"], vazado=True), topo=0, base=22, alinhar="center")]
    links = [(a, b.replace("{whatsapp}", B.link_whatsapp(g["whatsapp"], "Oi, vi o convite do Mercado do Bem")))
             for a, b in g["rodape_links"]]
    rodape = B.rodape(g["rodape"], links, g["empresa"])
    rodape = rodape.replace("</td></tr>", f'<p style="margin:14px 0 0 0;"><a href="{{SAIR}}" style="color:{B.APOIO};font-size:11px;">'
                                          f'{B.esc(d["sair"])}</a></p>{{PIXEL}}</td></tr>', 1)
    linhas.append(rodape)
    marca = f"utm_source=email&amp;utm_medium=email&amp;utm_campaign=convite-mercado-do-bem&amp;utm_content={qual}"
    html = re.sub(r'href="(https://annis\.store[^"]*)"',
                  lambda m: f'href="{m[1]}{"&amp;" if "?" in m[1] else "?"}{marca}"', B.documento(t["assunto"], t["previa"], linhas))
    html = _cores_do_cartaz(html)
    # O banner encosta no topo do bloco, sem a margem de cima da régua (Pedro, 06/12).
    html = html.replace('<tr><td align="center" style="padding:24px 0;">', '<tr><td align="center" style="padding:0 0 24px 0;">', 1)
    return {"assunto": t["assunto"], "html": html, "texto": modelos._texto_plano(html, t["previa"])}


def enviar(qual: str, simular: bool = False) -> None:
    agora = datetime.now(BRT)
    ini, fim = JANELA[qual]
    if not simular and not (ini <= agora < fim):
        raise SystemExit(f"{qual} fora da janela ({ini:%d/%m %Hh} a {fim:%d/%m %Hh}); nada enviado")
    d = modelos.textos()["convite_evento"]
    # Cada e-mail tem a sua aprovação quando a versão traz "aprovado" (o c2 tem a dele).
    ok = d[qual].get("aprovado", d.get("aprovado"))
    if not ok and not simular:
        DV._telegram(f"Convite do Mercado do Bem ({qual}) não saiu: falta aprovar o texto.")
        raise SystemExit("falta aprovar")
    if not simular:
        try:
            DV.sairam_por_email()
        except Exception as e:  # sem ler a caixa o envio segue
            print(f"caixa: {type(e).__name__}")
    novas = None
    pessoas = fila(qual)
    print(f"{qual}: {len(pessoas)} na fila")
    if simular:
        print(Counter(p["grupo"] for p in pessoas))
        return
    if pessoas:
        DV._telegram(f"Convite do Mercado do Bem ({qual}) começou a sair para {len(pessoas)} pessoas.")
    enviados, erros, copia = 0, [], False
    for p in pessoas:
        m = montar(qual, p["nome"], novas)
        token = secrets.token_urlsafe(9)
        try:
            with nuvem._conectar().begin() as con:
                con.execute(text("insert into campanha.divulgacao_envios (token, email, nome, grupo, qual)"
                                 " values (:t, :e, :n, 'convite', :q)"), {"t": token, "e": p["email"], "n": p["nome"], "q": f"convite-{qual}"})
                html, texto = motor.com_cliques(con, m["html"], m["texto"], f"div:{token}", f"convite-{qual}", "no_ar", False)
                html, texto = DV._finalizar(html, texto, token)
                cab = {"List-Unsubscribe": f"<{DV.SAIR}{token}>, <mailto:{DV.CONTATO}?subject=sair>"}
                mid = gmail.enviar(p["email"], m["assunto"], html, texto, cco=[] if copia else [DV.CONTATO],
                                   cabecalhos=cab, remetente=DV.REMETENTE)
                copia = True
                con.execute(text("update campanha.divulgacao_envios set message_id = :m where token = :t"), {"m": mid, "t": token})
                con.execute(text("insert into avisos.enviados (id, tipo) values (:i, :t) on conflict do nothing"),
                            {"i": f"conv:{qual}:{p['email']}", "t": f"convite {qual}"})
            enviados += 1
        except Exception as e:
            erros.append(f"{type(e).__name__}: {e}"[:160])
            if len(erros) >= 5:
                break
        time.sleep(DV.PAUSA)
    msg = f"Convite do Mercado do Bem ({qual}) saiu para {enviados} pessoas."
    if erros:
        msg += f" {len(erros)} erro(s), o primeiro: {erros[0]}"
    print(msg)
    DV._telegram(msg)
    if erros:
        raise SystemExit(1)


def previa(quais=("c1", "c2")) -> None:
    novas = None
    for qual in quais:
        m = montar(qual, "Michelle", novas)
        html, texto = DV._finalizar(m["html"], m["texto"], "previa")
        gmail.enviar(DV.CONTATO, f"[prévia convite {qual}] {m['assunto']}", html, texto, remetente=DV.REMETENTE)
        print(f"{qual}: {m['assunto']}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "previa":
        previa(tuple(a[1:]) or ("c1", "c2"))
    elif a and a[0] == "enviar":
        enviar(a[1], "--simular" in a)
    elif a and a[0] == "quem":
        p = fila("c1")
        print(len(p), Counter(x["grupo"] for x in p))
    else:
        print(__doc__)
