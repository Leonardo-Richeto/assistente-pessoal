"""Controle do i7 (Ficha 23): o único processo com o socket do Docker. Roda no container `controle`.

Regras:
- Só sabe fazer as ações da ficha: ler o estado, ler o log de um serviço, reiniciar/parar/subir um serviço e
  reiniciar/desligar o i7. Nada de comando livre: cada rota tem a ação fixa no código.
- Serviço é `projeto/servico` dos rótulos do Docker Compose; container sem esses rótulos fica de fora.
- No projeto do próprio controle, `servidor`, `tailscale`, `postgres` e `controle` só reiniciam (parar cortaria o
  caminho de volta pelo app).
- Ação que derruba a própria conversa (esses serviços e o i7) espera alguns segundos, para a resposta e a auditoria
  saírem antes.
- Pede `Authorization: Bearer <CONTROLE_TOKEN>`; sem ele, 401. Só o servidor do assistente tem o token.
"""

import hmac
import logging
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

log = logging.getLogger("assistente.controle")

ROTULO_PROJETO = "com.docker.compose.project"
ROTULO_SERVICO = "com.docker.compose.service"
ROTULO_AVULSO = "com.docker.compose.oneoff"  # `docker compose run`: fica de fora
TIMEOUT_ACAO = 180  # stop/restart esperam o stop_grace_period do serviço (frigate, paperless)
SO_REINICIAR = {"servidor", "tailscale", "postgres", "controle"}  # no projeto do próprio controle (regra 5)
# Executam depois de alguns segundos: derrubam a conversa, ou (postgres) a auditoria que o servidor grava em seguida.
AGENDADOS = {"servidor", "tailscale", "controle", "postgres"}
DERRUBAM_A_CONVERSA = {"servidor", "tailscale", "controle"}
ACOES_SERVICO = {"reiniciar", "parar", "subir"}
ACOES_I7 = {"reiniciar": "reboot", "desligar": "poweroff"}
MAX_LINHAS = 200
TAMANHO_LINHA = 500
MAX_QUEDAS = 10
ESPERA_SEGUNDOS = 3


class ErroControle(Exception):
    """Pedido recusado ou falha do Docker; vira 4xx/5xx com a mensagem."""

    def __init__(self, mensagem: str, status: int = 400):
        super().__init__(mensagem)
        self.status = status


@dataclass
class Config:
    token: str = field(default_factory=lambda: os.environ.get("CONTROLE_TOKEN", ""))
    socket: str = field(default_factory=lambda: os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock"))
    raiz: str = field(default_factory=lambda: os.environ.get("CONTROLE_RAIZ", "/host"))
    discos: list[str] = field(default_factory=lambda: [d.strip() for d in os.environ.get(
        "CONTROLE_DISCOS", "/,/srv").split(",") if d.strip()])
    wtmpdb: str = field(default_factory=lambda: os.environ.get("CONTROLE_WTMPDB", "/host/var/lib/wtmpdb/wtmp.db"))
    projeto_nathalia: str = field(default_factory=lambda: os.environ.get("CONTROLE_PROJETO_NATHALIA", ""))
    fuso: str = field(default_factory=lambda: os.environ.get("TZ", "America/Sao_Paulo"))
    # Só para testes: sem isto, lê o projeto e a imagem do próprio container pelo Docker.
    projeto_proprio: str = field(default_factory=lambda: os.environ.get("CONTROLE_PROJETO", ""))


class Docker:
    """API do Docker pelo socket. Só as rotas que este módulo usa."""

    def __init__(self, socket: str, transporte: httpx2.BaseTransport | None = None):
        self._http = httpx2.Client(base_url="http://docker", timeout=30,
                                   transport=transporte or httpx2.HTTPTransport(uds=socket))

    def _chamar(self, metodo: str, caminho: str, **kw) -> httpx2.Response:
        try:
            r = self._http.request(metodo, caminho, **kw)
        except httpx2.HTTPError as e:
            raise ErroControle(f"o Docker não respondeu: {type(e).__name__}", 502) from e
        if r.status_code >= 400 and r.status_code != 304:  # 304: já estava no estado pedido
            raise ErroControle(f"o Docker respondeu {r.status_code} em {caminho.split('?')[0]}", 502)
        return r

    def containers(self) -> list[dict]:
        return self._chamar("GET", "/containers/json", params={"all": "true"}).json()

    def inspecionar(self, id_: str) -> dict:
        return self._chamar("GET", f"/containers/{id_}/json").json()

    def estatisticas(self, id_: str) -> dict:
        return self._chamar("GET", f"/containers/{id_}/stats", params={"stream": "false"}).json()

    def logs(self, id_: str, linhas: int) -> bytes:
        return self._chamar("GET", f"/containers/{id_}/logs",
                            params={"stdout": "1", "stderr": "1", "tail": str(linhas), "timestamps": "1"}).content

    def acao(self, id_: str, verbo: str) -> None:  # restart | stop | start
        self._chamar("POST", f"/containers/{id_}/{verbo}", timeout=TIMEOUT_ACAO)

    def rodar_no_host(self, imagem: str, comando: list[str]) -> None:
        """Container temporário com o PID do host, que entra no host por nsenter e roda o comando fixo."""
        corpo = {"Image": imagem, "User": "0", "Entrypoint": ["nsenter"],
                 "Cmd": ["-t", "1", "-m", "-u", "-i", "-n", "-p", "--", *comando],
                 "HostConfig": {"Privileged": True, "PidMode": "host", "AutoRemove": True}}
        id_ = self._chamar("POST", "/containers/create", json=corpo).json()["Id"]
        self.acao(id_, "start")


# ---------------- Host ----------------


def _ler(caminho: str) -> str | None:
    try:
        return Path(caminho).read_text()
    except OSError:
        return None


def _cpu_total() -> tuple[int, int] | None:
    texto = _ler("/proc/stat")
    if not texto:
        return None
    campos = [int(x) for x in texto.splitlines()[0].split()[1:]]
    ocioso = campos[3] + (campos[4] if len(campos) > 4 else 0)
    return sum(campos), ocioso


def _uso_cpu(intervalo: float = 0.5) -> float | None:
    a = _cpu_total()
    time.sleep(intervalo)
    b = _cpu_total()
    if not a or not b or b[0] == a[0]:
        return None
    return round(100 * (1 - (b[1] - a[1]) / (b[0] - a[0])), 1)


def _memoria() -> dict | None:
    texto = _ler("/proc/meminfo")
    if not texto:
        return None
    kb = {linha.split(":")[0]: int(linha.split()[1]) for linha in texto.splitlines() if len(linha.split()) >= 2}
    total, livre = kb.get("MemTotal", 0), kb.get("MemAvailable", 0)
    if not total:
        return None
    return {"total_gb": round(total / 1024**2, 1), "usada_gb": round((total - livre) / 1024**2, 1),
            "por_cento": round(100 * (total - livre) / total, 1)}


def _temperatura() -> float | None:
    """Temperatura do processador: coretemp (pacote) ou a maior zona térmica."""
    for hw in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        if (_ler(str(hw / "name")) or "").strip() == "coretemp":
            v = _ler(str(hw / "temp1_input"))
            if v and v.strip().isdigit():
                return int(v) / 1000
    valores = []
    for zona in Path("/sys/class/thermal").glob("thermal_zone*"):
        v = _ler(str(zona / "temp"))
        if v and v.strip().lstrip("-").isdigit():
            valores.append(int(v) / 1000)
    return max(valores) if valores else None


def _discos(raiz: str, caminhos: list[str]) -> list[dict]:
    saida, vistos = [], set()
    for c in caminhos:
        alvo = os.path.join(raiz, c.lstrip("/"))
        try:
            st, dev = os.statvfs(alvo), os.stat(alvo).st_dev
        except OSError:
            continue
        if dev in vistos or not st.f_blocks:
            continue
        vistos.add(dev)
        total, livre = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
        saida.append({"caminho": c, "total_gb": round(total / 1024**3, 1), "livre_gb": round(livre / 1024**3, 1),
                      "por_cento": round(100 * (total - livre) / total, 1)})
    return saida


def _quando(valor, tz: ZoneInfo) -> str | None:
    """Tempo do wtmpdb (microssegundos desde 1970; aceita ms e s) em ISO no fuso local."""
    if not valor:
        return None
    v = float(valor)
    v = v / 1e6 if v > 1e14 else v / 1e3 if v > 1e11 else v
    return datetime.fromtimestamp(v, timezone.utc).astimezone(tz).isoformat(timespec="minutes")


def quedas(caminho: str, tz: ZoneInfo) -> list[dict] | None:
    """Últimos boots pelo wtmpdb do host (o que o `last -x` lê). Boot sem desligamento, seguido de outro, foi queda."""
    if not Path(caminho).exists():
        return None
    linhas = None
    # Montagem só de leitura: se o modo ro não abrir (WAL pede o -shm), tenta como imutável.
    for modo in ("mode=ro", "immutable=1"):
        try:
            con = sqlite3.connect(f"file:{caminho}?{modo}", uri=True)
            try:
                linhas = con.execute("SELECT Login, Logout FROM wtmp WHERE User = 'reboot' ORDER BY Login").fetchall()
            finally:
                con.close()
            break
        except sqlite3.Error as e:
            log.warning("controle: não li o wtmpdb com %s (%s)", modo, type(e).__name__)
    if linhas is None:
        return None
    saida = []
    for i, (ligou, desligou) in enumerate(linhas):
        atual = i == len(linhas) - 1
        tipo = "atual" if atual else ("normal" if desligou else "queda")
        item = {"ligou": _quando(ligou, tz), "desligou": _quando(desligou, tz), "tipo": tipo}
        if not atual:
            item["voltou"] = _quando(linhas[i + 1][0], tz)
        saida.append(item)
    return list(reversed(saida[-MAX_QUEDAS:]))


# ---------------- Containers ----------------


def _uso(st: dict) -> tuple[float | None, float | None]:
    try:
        cpu, pre = st["cpu_stats"], st["precpu_stats"]
        delta = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
        sistema = cpu["system_cpu_usage"] - pre["system_cpu_usage"]
        nucleos = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [1])
        pct = round(100 * delta / sistema * nucleos, 1) if sistema > 0 else 0.0
    except (KeyError, TypeError):
        pct = None
    try:
        mem = st["memory_stats"]
        extra = mem.get("stats") or {}
        usado = mem["usage"] - extra.get("inactive_file", extra.get("total_inactive_file", 0))  # cgroup v2 | v1
        ram = round(usado / 1024**2, 1)
    except (KeyError, TypeError):
        ram = None
    return pct, ram


def _desmultiplexar(dados: bytes) -> str:
    """Log do Docker sem TTY vem em quadros: 8 bytes de cabeçalho (tipo, 0, 0, 0, tamanho) e o texto."""
    if len(dados) < 8 or dados[0] not in (1, 2) or dados[1:4] != b"\0\0\0":
        return dados.decode("utf-8", "replace")
    partes, i = [], 0
    while i + 8 <= len(dados):
        tamanho = int.from_bytes(dados[i + 4:i + 8], "big")
        partes.append(dados[i + 8:i + 8 + tamanho])
        i += 8 + tamanho
    return b"".join(partes).decode("utf-8", "replace")


class Controle:
    def __init__(self, cfg: Config, docker: Docker, agendar=None):
        self.cfg = cfg
        self.docker = docker
        self.tz = ZoneInfo(cfg.fuso)
        self._agendar = agendar or self._depois
        self._proprio: tuple[str, str] | None = None

    @staticmethod
    def _depois(funcao) -> None:
        def rodar():
            time.sleep(ESPERA_SEGUNDOS)
            try:
                funcao()
            except Exception as e:  # a resposta já saiu: o log é o que sobra
                log.error("controle: ação agendada falhou (%s)", e)
        threading.Thread(target=rodar, daemon=True).start()

    def proprio(self) -> tuple[str, str]:
        """Projeto e imagem do próprio container (regra 5 e reinício do i7). Falha fechado: sem saber o projeto, nenhuma
        ação passa (senão `parar servidor` escaparia da regra 5). Resultado incompleto não fica guardado."""
        if self._proprio is None:
            projeto, imagem = self.cfg.projeto_proprio, ""
            try:
                eu = self.docker.inspecionar(os.environ.get("HOSTNAME", ""))
                projeto = projeto or ((eu.get("Config") or {}).get("Labels") or {}).get(ROTULO_PROJETO, "")
                imagem = eu.get("Image", "")
            except ErroControle:
                pass
            if not projeto:
                raise ErroControle("não sei o projeto do próprio controle; nenhuma ação até resolver", 503)
            if not imagem:
                return projeto, ""
            self._proprio = (projeto, imagem)
        return self._proprio

    def _servicos(self) -> dict[str, dict]:
        saida: dict[str, dict] = {}
        for c in self.docker.containers():
            r = c.get("Labels") or {}
            if not (r.get(ROTULO_PROJETO) and r.get(ROTULO_SERVICO)) or r.get(ROTULO_AVULSO) == "True":
                continue
            nome = f"{r[ROTULO_PROJETO]}/{r[ROTULO_SERVICO]}"
            if nome not in saida or (c.get("State") == "running" and saida[nome].get("State") != "running"):
                saida[nome] = c  # réplica: fica a que está rodando
        return saida

    def _achar(self, servico: str) -> dict:
        c = self._servicos().get(servico)
        if c is None:
            raise ErroControle(f"serviço fora da lista: {servico!r} (use o nome `projeto/servico` de consultar_servidor)",
                               404)
        return c

    # ---------- Leitura ----------

    def estado(self) -> dict:
        servicos = self._servicos()

        def um(item):
            nome, c = item
            info = self.docker.inspecionar(c["Id"])
            st = info.get("State") or {}
            pct = ram = None
            if st.get("Running"):
                try:
                    pct, ram = _uso(self.docker.estatisticas(c["Id"]))
                except ErroControle:
                    pass
            saude = (st.get("Health") or {}).get("Status")
            estado = st.get("Status")
            codigo = st.get("ExitCode")
            alerta = (saude == "unhealthy" or estado in ("restarting", "dead")
                      or (estado == "exited" and codigo not in (0, None)) or (info.get("RestartCount") or 0) > 0)
            return {"servico": nome, "estado": estado, "saude": saude, "codigo_saida": codigo if estado == "exited" else None,
                    "reinicios": info.get("RestartCount") or 0, "desde": st.get("StartedAt"),
                    "cpu_por_cento": pct, "ram_mb": ram, "alerta": alerta}

        with ThreadPoolExecutor(max_workers=8) as ex:
            containers = sorted(ex.map(um, servicos.items()), key=lambda c: c["servico"])
        uptime = _ler("/proc/uptime")
        carga = _ler("/proc/loadavg")
        return {
            "host": {
                "ligado_ha_horas": round(float(uptime.split()[0]) / 3600, 1) if uptime else None,
                "carga": [float(x) for x in carga.split()[:3]] if carga else None,
                "nucleos": os.cpu_count(),
                "cpu_por_cento": _uso_cpu(),
                "memoria": _memoria(),
                "temperatura_c": _temperatura(),
                "discos": _discos(self.cfg.raiz, self.cfg.discos),
            },
            "containers": containers,
            "alertas": [c["servico"] for c in containers if c["alerta"]],
            "quedas": quedas(self.cfg.wtmpdb, self.tz),
        }

    def logs(self, servico: str, linhas: int) -> dict:
        linhas = max(1, min(int(linhas), MAX_LINHAS))
        c = self._achar(servico)
        texto = _desmultiplexar(self.docker.logs(c["Id"], linhas))
        saida = [l[:TAMANHO_LINHA] for l in texto.splitlines() if l.strip()][-linhas:]
        return {"servico": servico, "linhas": saida}

    # ---------- Ações ----------

    def _aviso(self, projeto: str, nome: str, acao: str) -> str | None:
        proprio, _ = self.proprio()
        avisos = []
        if projeto == proprio and nome in DERRUBAM_A_CONVERSA:
            avisos.append("a conversa vai cair; o acesso pelo app pode levar até ~20 min para voltar")
        if projeto == proprio and nome == "postgres":
            avisos.append("as ferramentas do assistente param por ~1 min")
        if self.cfg.projeto_nathalia and projeto == self.cfg.projeto_nathalia and acao != "subir":
            avisos.append("a Nathalia fica sem o assistente enquanto isso")
        return "; ".join(avisos) or None

    def servico(self, servico: str, acao: str, executar: bool) -> dict:
        if acao not in ACOES_SERVICO:
            raise ErroControle(f"ação fora da lista: {acao!r} (reiniciar, parar ou subir)")
        c = self._achar(servico)
        projeto, nome = servico.split("/", 1)
        proprio, _ = self.proprio()
        if projeto == proprio and nome in SO_REINICIAR and acao != "reiniciar":
            raise ErroControle(f"{servico} só reinicia: {acao} cortaria o caminho de volta pelo app", 403)
        aviso = self._aviso(projeto, nome, acao)
        if not executar:
            return {"servico": servico, "acao": acao, "estado": c.get("State"), "aviso": aviso}
        verbo = {"reiniciar": "restart", "parar": "stop", "subir": "start"}[acao]
        if projeto == proprio and nome in AGENDADOS:
            self._agendar(lambda: self.docker.acao(c["Id"], verbo))
            return {"servico": servico, "acao": acao, "agendado": True, "aviso": aviso}
        self.docker.acao(c["Id"], verbo)
        depois = (self.docker.inspecionar(c["Id"]).get("State") or {}).get("Status")
        return {"servico": servico, "acao": acao, "agendado": False, "estado_depois": depois, "aviso": aviso}

    def i7(self, acao: str, executar: bool) -> dict:
        if acao not in ACOES_I7:
            raise ErroControle(f"ação fora da lista: {acao!r} (reiniciar ou desligar)")
        aviso = "a conversa cai e tudo no i7 para; volta em ~3 min, e o acesso pelo app em até ~20 min"
        if acao == "desligar":
            aviso = ("o i7 e tudo nele param, inclusive a Nathalia e as câmeras; só volta ligando na mão ou "
                     "desligando e ligando a tomada pelo app da Alexa")
        if not executar:
            return {"acao": acao, "aviso": aviso}
        _, imagem = self.proprio()
        if not imagem:
            raise ErroControle("não achei a imagem do controle para entrar no host", 500)
        self._agendar(lambda: self.docker.rodar_no_host(imagem, ["systemctl", ACOES_I7[acao]]))
        return {"acao": acao, "agendado": True, "aviso": aviso}


# ---------------- HTTP ----------------


def criar_app(controle: Controle) -> Starlette:
    if not controle.cfg.token:
        raise SystemExit("falta CONTROLE_TOKEN")

    def protegido(funcao):
        async def rota(req: Request):
            dado = req.headers.get("authorization", "")
            if not hmac.compare_digest(dado.encode(), f"Bearer {controle.cfg.token}".encode()):
                return JSONResponse({"erro": "sem autorização"}, 401)
            try:
                corpo = await req.json() if req.method == "POST" else {}
                if not isinstance(corpo, dict):
                    raise ErroControle("corpo precisa ser um objeto JSON")
                return JSONResponse(await run_in_threadpool(funcao, req, corpo))  # Docker e /proc bloqueiam
            except ErroControle as e:
                return JSONResponse({"erro": str(e)}, e.status)
            except ValueError:
                return JSONResponse({"erro": "pedido inválido"}, 400)
        return rota

    rotas = [
        Route("/estado", protegido(lambda req, c: controle.estado()), methods=["GET"]),
        Route("/logs", protegido(lambda req, c: controle.logs(req.query_params.get("servico", ""),
                                                              int(req.query_params.get("linhas", "50")))),
              methods=["GET"]),
        Route("/servico", protegido(lambda req, c: controle.servico(str(c.get("servico", "")), str(c.get("acao", "")),
                                                                    c.get("executar") is True)), methods=["POST"]),
        Route("/i7", protegido(lambda req, c: controle.i7(str(c.get("acao", "")), c.get("executar") is True)),
              methods=["POST"]),
    ]
    return Starlette(routes=rotas)


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config()
    app = criar_app(Controle(cfg, Docker(cfg.socket)))
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("CONTROLE_PORTA", "8090")), log_level="warning")


if __name__ == "__main__":
    main()
