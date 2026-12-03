#!/usr/bin/env python3
"""Aplica rede/deploy/configuracao.json (Ficha 19) no AdGuard Home pela API. Idempotente.

    REDE_HOME=/srv/rede python3 -I rede/scripts/configurar.py            # aplica e diz o que mudou
    REDE_HOME=/srv/rede python3 -I rede/scripts/configurar.py --conferir # só confere; saída 1 se algo difere

Lê ADGUARD_USUARIO, ADGUARD_SENHA e PORTA_PAINEL_HOST do $REDE_HOME/.env (usuário e senha do assistente de instalação).
As listas do arquivo são a fonte: lista fora dele fica desligada (não é apagada). As regras do dono (as do assistente,
`bloquear_dominio`/`liberar_dominio`) não são tocadas. Só a biblioteca padrão; roda no i7 e no Mac.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
ARQUIVO = RAIZ / "deploy" / "configuracao.json"
DIA_MS = 86_400_000
DIAS = {"dom": "sun", "seg": "mon", "ter": "tue", "qua": "wed", "qui": "thu", "sex": "fri", "sab": "sat"}
FUSO = "America/Sao_Paulo"


class Falha(Exception):
    pass


def ler_env(arquivo: Path) -> dict[str, str]:
    valores: dict[str, str] = {}
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if linha and not linha.startswith("#") and "=" in linha:
            chave, valor = linha.split("=", 1)
            valor = valor.strip()
            if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
                valor = valor[1:-1]
            valores[chave.strip()] = valor
    return valores


def hhmm_ms(texto: str) -> int:
    h, _, m = texto.partition(":")
    if not (h.isdigit() and m.isdigit() and 0 <= int(h) <= 24 and 0 <= int(m) < 60):
        raise Falha(f"horário inválido: {texto!r} (use HH:MM)")
    ms = (int(h) * 60 + int(m)) * 60_000
    if ms > DIA_MS:
        raise Falha(f"horário inválido: {texto!r}")
    return ms


def agenda(liberado: dict[str, list[str]]) -> dict:
    """Janelas LIBERADAS por dia → `schedule` do AdGuard (períodos em que o bloqueio de serviços pausa)."""
    saida: dict = {"time_zone": FUSO}
    for dia, janela in liberado.items():
        if dia not in DIAS:
            raise Falha(f"dia inválido em bloqueio_por_horario.liberado: {dia!r} (use {', '.join(DIAS)})")
        if len(janela) != 2:
            raise Falha(f"{dia}: a janela é [\"HH:MM\", \"HH:MM\"]")
        inicio, fim = hhmm_ms(janela[0]), hhmm_ms(janela[1])
        if inicio >= fim:
            raise Falha(f"{dia}: o início da janela liberada precisa vir antes do fim (uma janela por dia)")
        saida[DIAS[dia]] = {"start": inicio, "end": fim}
    return saida


class AdGuard:
    def __init__(self, base: str, usuario: str, senha: str):
        self.base = base.rstrip("/")
        self.auth = "Basic " + base64.b64encode(f"{usuario}:{senha}".encode()).decode()

    def chamar(self, metodo: str, caminho: str, corpo=None):
        dados = json.dumps(corpo).encode() if corpo is not None else None
        cabecalhos = {"Authorization": self.auth}
        if dados is not None:  # o AdGuard recusa (415) corpo vazio com Content-Type JSON
            cabecalhos["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + "/control/" + caminho, data=dados, method=metodo, headers=cabecalhos)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                texto = r.read().decode()
        except urllib.error.HTTPError as e:
            raise Falha(f"{metodo} {caminho}: HTTP {e.code} {e.read().decode(errors='replace')[:200]}") from e
        except OSError as e:
            raise Falha(f"o AdGuard não respondeu em {self.base}: {e}") from e
        try:
            return json.loads(texto) if texto.strip() else None
        except json.JSONDecodeError:
            return texto


def plano(conf: dict, atual: dict) -> list[tuple[str, str, str, object]]:
    """Diferenças entre o arquivo e o AdGuard: (descrição, método, caminho, corpo). Vazio = nada a fazer."""
    passos: list[tuple[str, str, str, object]] = []
    status, filtros, dns = atual["status"], atual["filtros"], atual["dns"]

    if status.get("protection_enabled") != conf["protecao"]:
        passos.append((f"proteção → {conf['protecao']}", "POST", "protection", {"enabled": conf["protecao"]}))
    if atual["navegacao_segura"].get("enabled") != conf["navegacao_segura"]:
        acao = "enable" if conf["navegacao_segura"] else "disable"
        passos.append((f"navegação segura → {conf['navegacao_segura']}", "POST", f"safebrowsing/{acao}", None))
    if atual["parental"].get("enabled") != conf["controle_parental"]:
        acao = "enable" if conf["controle_parental"] else "disable"
        passos.append((f"controle parental → {conf['controle_parental']}", "POST", f"parental/{acao}", None))
    busca = dict(atual["busca_segura"])
    if busca.get("enabled") != conf["busca_segura"]:
        busca["enabled"] = conf["busca_segura"]
        passos.append((f"busca segura → {conf['busca_segura']}", "PUT", "safesearch/settings", busca))

    if not filtros.get("enabled") or filtros.get("interval") != 24:
        passos.append(("filtros ligados, atualização a cada 24 h", "POST", "filtering/config",
                       {"enabled": True, "interval": 24}))
    existentes = {f["url"]: f for f in filtros.get("filters") or []}
    desejadas = {l["url"]: l for l in conf["listas"]}
    for url, lista in desejadas.items():
        if url not in existentes:
            passos.append((f"lista nova: {lista['nome']}", "POST", "filtering/add_url",
                           {"name": lista["nome"], "url": url, "whitelist": False}))
        elif not existentes[url].get("enabled"):
            passos.append((f"lista ligada: {lista['nome']}", "POST", "filtering/set_url",
                           {"url": url, "whitelist": False,
                            "data": {"name": existentes[url]["name"], "url": url, "enabled": True}}))
    for url, f in existentes.items():
        if url not in desejadas and f.get("enabled"):
            passos.append((f"lista desligada (fora do arquivo): {f['name']}", "POST", "filtering/set_url",
                           {"url": url, "whitelist": False, "data": {"name": f["name"], "url": url, "enabled": False}}))

    mudar_dns = {k: v for k, v in conf["dns"].items() if (dns.get(k) or []) != v}
    if mudar_dns:
        passos.append((f"servidores de fora: {', '.join(mudar_dns)}", "POST", "dns_config", mudar_dns))

    for nome, chave, caminho in (("registro", "registro_dias", "querylog/config/update"),
                                 ("estatísticas", "estatisticas_dias", "stats/config/update")):
        cfg = dict(atual[nome])
        alvo = conf[chave] * DIA_MS
        if not cfg.get("enabled") or cfg.get("interval") != alvo:
            cfg.update(enabled=True, interval=alvo)
            passos.append((f"{nome}: {conf[chave]} dias", "PUT", caminho, cfg))

    bh = conf["bloqueio_por_horario"]
    ids = sorted(bh["servicos"]) if bh["ativo"] else []
    sched = agenda(bh["liberado"]) if bh["ativo"] else {"time_zone": FUSO}
    servicos = atual["servicos"]
    # Dia sem janela pode vir omitido ou zerado: os dois querem dizer "sem pausa".
    sched_atual = {k: v for k, v in (servicos.get("schedule") or {}).items()
                   if k == "time_zone" or (v and (v.get("start") or v.get("end")))}
    sched_atual.setdefault("time_zone", FUSO)
    if sorted(servicos.get("ids") or []) != ids or sched_atual != sched:
        desc = f"bloqueio por horário: {', '.join(ids)}" if ids else "bloqueio por horário: desligado"
        passos.append((desc, "PUT", "blocked_services/update", {"ids": ids, "schedule": sched}))
    return passos


def ler_atual(ag: AdGuard) -> dict:
    return {
        "status": ag.chamar("GET", "status"),
        "navegacao_segura": ag.chamar("GET", "safebrowsing/status"),
        "parental": ag.chamar("GET", "parental/status"),
        "busca_segura": ag.chamar("GET", "safesearch/status"),
        "filtros": ag.chamar("GET", "filtering/status"),
        "dns": ag.chamar("GET", "dns_info"),
        "registro": ag.chamar("GET", "querylog/config"),
        "estatísticas": ag.chamar("GET", "stats/config"),
        "servicos": ag.chamar("GET", "blocked_services/get"),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="configurar", description=__doc__.splitlines()[0])
    p.add_argument("--conferir", action="store_true", help="só confere; não muda nada")
    p.add_argument("--env", help="arquivo .env (padrão: $REDE_HOME/.env)")
    a = p.parse_args(argv)
    try:
        if a.env:
            env_arq = Path(a.env)
        elif os.environ.get("REDE_HOME"):
            env_arq = Path(os.environ["REDE_HOME"]) / ".env"
        else:
            raise Falha("defina REDE_HOME=<pasta do estado do DNS> ou use --env.")
        env = ler_env(env_arq)
        faltam = [c for c in ("ADGUARD_USUARIO", "ADGUARD_SENHA", "PORTA_PAINEL_HOST") if not env.get(c)]
        if faltam:
            raise Falha(f"faltam em {env_arq}: {', '.join(faltam)}")
        conf = json.loads(ARQUIVO.read_text(encoding="utf-8"))
        ag = AdGuard(f"http://127.0.0.1:{env['PORTA_PAINEL_HOST']}", env["ADGUARD_USUARIO"], env["ADGUARD_SENHA"])
        passos = plano(conf, ler_atual(ag))
        if not passos:
            print("configurar: o AdGuard está como a Ficha 19 pede.")
            return 0
        for desc, metodo, caminho, corpo in passos:
            if a.conferir:
                print(f"configurar: difere: {desc}")
                continue
            ag.chamar(metodo, caminho, corpo)
            print(f"configurar: {desc}")
        if a.conferir:
            return 1
        restante = plano(conf, ler_atual(ag))
        if restante:
            print("configurar: ERRO: ainda difere: " + "; ".join(d for d, *_ in restante), file=sys.stderr)
            return 1
        print("configurar: pronto.")
        return 0
    except Falha as e:
        print(f"configurar: ERRO: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
