#!/usr/bin/env python3
"""Troca o DNS que o DHCP do roteador da Vivo (Mitrastar GPT-2742GX4X5) entrega aos aparelhos de casa.

    python3 -I rede/scripts/dns-casa.py status     # mostra o DNS que o roteador entrega hoje
    python3 -I rede/scripts/dns-casa.py adguard    # entrega o AdGuard (DNS_ADGUARD) como primário e secundário
    python3 -I rede/scripts/dns-casa.py roteador   # volta ao padrão: o próprio roteador (plano B se o i7 cair)

Opções: --env <arquivo> (padrão: $REDE_HOME/.env, senão o .env na raiz do repositório) e --simular (mostra o que
seria enviado e não grava). Lê ROTEADOR_IP, ROTEADOR_USUARIO, ROTEADOR_SENHA e DNS_ADGUARD do .env.

Só o campo de DNS muda: os outros campos do DHCP são lidos do roteador e reenviados iguais. O roteador bloqueia o
login depois de 3 senhas erradas, por isso o script tenta uma vez só. Os aparelhos pegam o DNS novo quando renovam o
IP (até 4 h); para ser na hora, desligue e ligue o Wi-Fi do aparelho. Roda no Mac e no i7, só com a biblioteca padrão.
"""
from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import ipaddress
import os
import random
import re
import socket
import struct
import sys
import urllib.parse
import urllib.request
from pathlib import Path

PAGINA_LOGIN = "/cgi-bin/login.cgi"
PAGINA_LAN = "/cgi-bin/settings-local-network.cgi"
PAGINA_SAIR = "/cgi-bin/logout.cgi"
RAIZ_REPO = Path(__file__).resolve().parents[2]
# ROUTER_* são os nomes antigos do .env do Mac; ROTEADOR_* valem primeiro.
CHAVES = {"ip": ("ROTEADOR_IP",), "usuario": ("ROTEADOR_USUARIO", "ROUTER_USER"),
          "senha": ("ROTEADOR_SENHA", "ROUTER_PASSWORD"), "adguard": ("DNS_ADGUARD",)}


class Falha(Exception):
    """Erro com mensagem para o usuário; o script para sem gravar nada."""


# ---------- .env ----------

def ler_env(arquivo: Path) -> dict[str, str]:
    """Lê KEY=valor sem executar nada; a última ocorrência vale; tira aspas em volta."""
    valores: dict[str, str] = {}
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        valor = valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
            valor = valor[1:-1]
        valores[chave.strip()] = valor
    return valores


def configuracao(env: dict[str, str], precisa_adguard: bool) -> dict[str, str]:
    conf: dict[str, str] = {}
    for nome, chaves in CHAVES.items():
        conf[nome] = next((env[c] for c in chaves if env.get(c)), "")
    exigidas = ["ip", "usuario", "senha"] + (["adguard"] if precisa_adguard else [])
    faltam = [CHAVES[n][0] for n in exigidas if not conf[n]]
    if faltam:
        raise Falha(f"faltam no .env: {', '.join(faltam)}")
    for nome in ("ip", "adguard"):
        if conf[nome] and not ip_privado(conf[nome]):
            raise Falha(f"{CHAVES[nome][0]} ({conf[nome]}) não é um IP da rede local.")
    return conf


def ip_privado(valor: str) -> bool:
    """IP da rede local de verdade: privado, sem loopback (127.x) nem link-local (169.254.x)."""
    try:
        ip = ipaddress.IPv4Address(valor)
    except ValueError:
        return False
    return ip.is_private and not ip.is_loopback and not ip.is_link_local


# ---------- página do roteador ----------

def hash_senha(senha: str, sid: str) -> str:
    """O mesmo cálculo do login.cgi: md5(encodeURIComponent(senha) com %xx minúsculo + ":" + sid)."""
    codificada = urllib.parse.quote(senha, safe="-_.!~*'()")
    codificada = re.sub(r"%[0-9A-F]{2}", lambda m: m.group(0).lower(), codificada)
    return hashlib.md5(f"{codificada}:{sid}".encode()).hexdigest()


def _js(html: str, variavel: str) -> str:
    m = re.search(rf'var {variavel}\s*=\s*"([^"]*)"', html)
    if not m:
        raise Falha(f"não achei '{variavel}' na página do DHCP: o firmware mudou? Nada foi gravado.")
    return m.group(1)


def ler_dhcp(html: str) -> dict[str, str]:
    """Estado atual do DHCP, lido da página settings-local-network.cgi."""
    dns = re.findall(r'dnsmanual\s*=\s*"([^"]*)"', html)
    if len(dns) != 2:
        raise Falha("não achei os dois campos de DNS na página do DHCP: o firmware mudou? Nada foi gravado.")
    modo = re.search(r'name="input_dns"[^>]*VALUE="([01])"\s+checked', html)
    dhcp = re.search(r'name="dhcpTypeRadio"\s+VALUE="([01])"\s+checked', html)
    if not modo or not dhcp:
        raise Falha("não achei o estado do DNS ou do DHCP na página: o firmware mudou? Nada foi gravado.")
    estado = {
        "ip": _js(html, "IP"), "mascara": _js(html, "Mask"), "inicio": _js(html, "Pool_Start"),
        "tamanho": _js(html, "PoolSize"), "lease": _js(html, "LeaseTime"),
        "dns_manual": modo.group(1), "dhcp": dhcp.group(1), "primario": dns[0], "secundario": dns[1],
    }
    for campo in ("ip", "mascara", "inicio"):
        ipaddress.IPv4Address(estado[campo])
    if not (estado["tamanho"].isdigit() and estado["lease"].isdigit()):
        raise Falha("tamanho da faixa ou lease do DHCP fora do formato: nada foi gravado.")
    return estado


def descrever(estado: dict[str, str]) -> str:
    if estado["dns_manual"] == "1":
        return f"DNS próprio: primário {estado['primario']}, secundário {estado['secundario']}"
    return f"DNS do próprio roteador ({estado['ip']})"


def dados_dhcp(estado: dict[str, str], modo: str, adguard: str = "") -> dict[str, str]:
    """Os mesmos campos que o DHCP_Save() da página envia, com os valores atuais e só o DNS trocado."""
    inicio = ipaddress.IPv4Address(estado["inicio"])
    fim = inicio + int(estado["tamanho"]) - 1
    dados = {
        "localNetWorkTabIndex": "1", "delnum": "NULL", "addFlag": "0", "DHCP_ApplyFlag": "1",
        "uiViewIPAddr": estado["ip"], "uiViewNetMask": estado["mascara"],
        "StartIp": estado["inicio"], "EndIp": str(fim),
        "PoolSize": "0",  # a página envia 0 (o cálculo está comentado no JavaScript do roteador)
        "dhcpTypeRadio": estado["dhcp"], "dhcp_LeaseTime": estado["lease"],
    }
    if modo == "adguard":
        if not adguard or adguard == estado["ip"]:
            raise Falha("DNS_ADGUARD vazio ou igual ao IP do roteador.")
        rede = ipaddress.IPv4Network(f"{estado['ip']}/{estado['mascara']}", strict=False)
        if ipaddress.IPv4Address(adguard) not in rede:
            raise Falha(f"DNS_ADGUARD ({adguard}) está fora da rede do roteador ({rede}).")
        dados.update(MLG_DNSServer1_LANSetup="1", PrimaryDns=adguard, SecondDns=adguard)
    elif modo == "roteador":
        dados.update(MLG_DNSServer1_LANSetup="2", PrimaryDns=estado["ip"], SecondDns=estado["ip"])
    else:
        raise Falha(f"modo desconhecido: {modo}")
    return dados


def no_modo(estado: dict[str, str], modo: str, adguard: str) -> bool:
    if modo == "roteador":
        return estado["dns_manual"] == "0"
    return estado["dns_manual"] == "1" and estado["primario"] == adguard and estado["secundario"] == adguard


# ---------- DNS ----------

def dns_responde(servidor: str, porta: int = 53, nome: str = "example.com", espera: float = 3.0) -> bool:
    """Manda uma consulta A e diz se veio resposta sem erro (rcode 0)."""
    ident = random.randint(0, 0xFFFF)
    pergunta = b"".join(bytes([len(p)]) + p.encode() for p in nome.split(".")) + b"\0"
    pacote = struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0) + pergunta + struct.pack(">HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(espera)
        try:
            s.sendto(pacote, (servidor, porta))
            resposta, _ = s.recvfrom(512)
        except OSError:
            return False
    if len(resposta) < 12:
        return False
    rid, flags, _, respostas = struct.unpack(">HHHH", resposta[:8])
    return rid == ident and bool(flags & 0x8000) and flags & 0x000F == 0 and respostas > 0


# ---------- sessão no roteador ----------

class Roteador:
    def __init__(self, ip: str):
        self.base = f"http://{ip}"
        self.abridor = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def _abrir(self, caminho: str, dados: dict[str, str] | None = None) -> str:
        corpo = urllib.parse.urlencode(dados).encode() if dados is not None else None
        try:
            with self.abridor.open(self.base + caminho, corpo, timeout=15) as r:
                return r.read().decode("utf-8", "replace")
        except OSError as e:
            raise Falha(f"o roteador não respondeu em {caminho}: {e}") from e

    def entrar(self, usuario: str, senha: str) -> None:
        html = self._abrir(PAGINA_LOGIN)
        m = re.search(r"var sid = '([0-9a-fA-F]+)'", html)
        if not m:
            raise Falha("não achei o sid na página de login: o firmware mudou?")
        self._abrir(PAGINA_LOGIN, {"Loginuser": usuario, "LoginPasswordValue": hash_senha(senha, m.group(1)),
                                   "acceptLoginIndex": "1"})

    def pagina_dhcp(self) -> str:
        html = self._abrir(PAGINA_LAN)
        if "form_DHCP" not in html:
            raise Falha("o login falhou (usuário ou senha errados, ou outra sessão aberta no painel). "
                        "Não tente de novo antes de conferir: o roteador bloqueia depois de 3 erros.")
        return html

    def gravar(self, dados: dict[str, str]) -> None:
        self._abrir(PAGINA_LAN, dados)

    def sair(self) -> None:
        try:
            self._abrir(PAGINA_SAIR)
        except Falha:
            pass


# ---------- comandos ----------

def achar_env(arg: str | None) -> Path:
    if arg:
        caminho = Path(arg).expanduser()
    elif os.environ.get("REDE_HOME"):
        caminho = Path(os.environ["REDE_HOME"]).expanduser() / ".env"
    else:
        caminho = RAIZ_REPO / ".env"
    if not caminho.is_file():
        raise Falha(f"sem o arquivo {caminho}. Use --env <arquivo> ou REDE_HOME=<pasta>.")
    return caminho


def executar(modo: str, env_arg: str | None, simular: bool) -> int:
    conf = configuracao(ler_env(achar_env(env_arg)), precisa_adguard=(modo == "adguard"))
    if modo == "adguard" and not simular and not dns_responde(conf["adguard"]):
        raise Falha(f"o AdGuard em {conf['adguard']} não respondeu a uma consulta DNS. "
                    "Não troquei nada: com ele fora do ar, a casa ficaria sem internet.")
    roteador = Roteador(conf["ip"])
    roteador.entrar(conf["usuario"], conf["senha"])
    try:
        estado = ler_dhcp(roteador.pagina_dhcp())
        print(f"hoje: {descrever(estado)}")
        print(f"      DHCP {'ligado' if estado['dhcp'] == '1' else 'desligado'}, roteador {estado['ip']}/{estado['mascara']}, "
              f"faixa a partir de {estado['inicio']} ({estado['tamanho']} IPs), lease {estado['lease']} s")
        if modo == "status":
            return 0
        if no_modo(estado, modo, conf["adguard"]):
            print("já está assim: nada a fazer.")
            return 0
        dados = dados_dhcp(estado, modo, conf["adguard"])
        if simular:
            print("simulação, nada gravado. Enviaria:")
            for chave, valor in dados.items():
                print(f"  {chave}={valor}")
            return 0
        try:
            roteador.gravar(dados)
            depois = ler_dhcp(roteador.pagina_dhcp())
        except Falha as e:
            raise Falha(f"gravei, mas não consegui conferir ({e}). Rode 'status' daqui a 1 min; os valores de antes "
                        "estão nas duas linhas 'hoje' acima.") from e
        print(f"agora: {descrever(depois)}")
        campos = ("ip", "mascara", "inicio", "tamanho", "lease", "dhcp")
        mudou = [c for c in campos if depois[c] != estado[c]]
        if mudou:
            print(f"ERRO: o roteador mudou outros campos do DHCP: {', '.join(mudou)}. Confira no painel.",
                  file=sys.stderr)
            return 1
        if not no_modo(depois, modo, conf["adguard"]):
            print("ERRO: o roteador não gravou o DNS pedido. Confira no painel.", file=sys.stderr)
            return 1
        print("pronto. Os aparelhos pegam o DNS novo ao renovar o IP; para ser na hora, desligue e ligue o Wi-Fi.")
        return 0
    finally:
        roteador.sair()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="dns-casa", description=__doc__.splitlines()[0])
    p.add_argument("modo", choices=("status", "adguard", "roteador"))
    p.add_argument("--env", help="arquivo .env (padrão: $REDE_HOME/.env, senão o .env do repositório)")
    p.add_argument("--simular", action="store_true", help="mostra o que seria enviado e não grava")
    a = p.parse_args(argv)
    try:
        return executar(a.modo, a.env, a.simular)
    except Falha as e:
        print(f"dns-casa: ERRO: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
