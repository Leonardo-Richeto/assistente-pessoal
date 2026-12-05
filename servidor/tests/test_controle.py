"""Container `controle` (Ficha 23), com um Docker falso (MockTransport) e um wtmpdb de teste. Sem Docker de verdade."""

import json
import sqlite3
from zoneinfo import ZoneInfo

import httpx2
import pytest
from starlette.testclient import TestClient

from assistente.controle import Config, Controle, Docker, ErroControle, _desmultiplexar, criar_app, quedas

TZ = ZoneInfo("America/Sao_Paulo")


def _container(id_, projeto, servico, estado="running"):
    return {"Id": id_, "State": estado, "Labels": {"com.docker.compose.project": projeto,
                                                  "com.docker.compose.service": servico}}


class DockerFalso:
    def __init__(self):
        self.lista = [
            _container("c1", "assistente", "servidor"),
            _container("c2", "assistente", "tailscale"),
            _container("c3", "assistente", "postgres"),
            _container("c4", "paperless", "webserver"),
            _container("c5", "assistente-nathalia", "servidor"),
            {"Id": "c6", "State": "running", "Labels": {}},  # fora do compose: fica de fora
        ]
        self.pedidos: list[tuple[str, str]] = []
        self.criado: dict | None = None

    def __call__(self, req: httpx2.Request) -> httpx2.Response:
        caminho = req.url.path
        self.pedidos.append((req.method, caminho))
        if caminho == "/containers/json":
            return httpx2.Response(200, json=self.lista)
        if caminho == "/containers/eu/json":
            return httpx2.Response(200, json={"Image": "sha256:imagem", "Config": {"Labels": {
                "com.docker.compose.project": "assistente"}}})
        if caminho.endswith("/json"):
            id_ = caminho.split("/")[2]
            saude = {"Status": "unhealthy"} if id_ == "c4" else None
            return httpx2.Response(200, json={"RestartCount": 2 if id_ == "c4" else 0, "State": {
                "Status": "running", "Running": True, "StartedAt": "2026-12-04T14:19:47Z", "Health": saude}})
        if caminho.endswith("/stats"):
            return httpx2.Response(200, json={
                "cpu_stats": {"cpu_usage": {"total_usage": 300}, "system_cpu_usage": 2000, "online_cpus": 4},
                "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 1000},
                "memory_stats": {"usage": 300 * 1024**2, "stats": {"inactive_file": 100 * 1024**2}}})
        if caminho.endswith("/logs"):
            texto = b"2026-12-05T10:00:00Z linha um\n2026-12-05T10:00:01Z linha dois\n"
            quadro = bytes([1, 0, 0, 0]) + len(texto).to_bytes(4, "big") + texto
            return httpx2.Response(200, content=quadro)
        if caminho == "/containers/create":
            self.criado = json.loads(req.content)
            return httpx2.Response(201, json={"Id": "temp"})
        if req.method == "POST":
            return httpx2.Response(204)
        return httpx2.Response(404)


@pytest.fixture
def docker():
    return DockerFalso()


@pytest.fixture
def agendadas():
    return []


@pytest.fixture
def controle(docker, agendadas, tmp_path, monkeypatch):
    monkeypatch.setenv("HOSTNAME", "eu")
    cfg = Config(token="segredo", raiz=str(tmp_path), discos=["/"], wtmpdb=str(tmp_path / "nao-existe.db"),
                 projeto_nathalia="assistente-nathalia", fuso="America/Sao_Paulo")
    return Controle(cfg, Docker("/x", transporte=httpx2.MockTransport(docker)), agendar=agendadas.append)


def test_estado_lista_so_servicos_do_compose_e_destaca(controle):
    e = controle.estado()
    nomes = [c["servico"] for c in e["containers"]]
    assert nomes == ["assistente-nathalia/servidor", "assistente/postgres", "assistente/servidor",
                     "assistente/tailscale", "paperless/webserver"]
    assert e["alertas"] == ["paperless/webserver"]
    c = next(c for c in e["containers"] if c["servico"] == "assistente/servidor")
    assert (c["cpu_por_cento"], c["ram_mb"]) == (80.0, 200.0)
    assert e["host"]["discos"][0]["caminho"] == "/"


def test_logs_desmultiplexa_e_limita(controle):
    r = controle.logs("paperless/webserver", 1)
    assert r["linhas"] == ["2026-12-05T10:00:01Z linha dois"]
    assert _desmultiplexar(b"texto puro\n") == "texto puro\n"


def test_servico_fora_da_lista_e_recusado(controle):
    with pytest.raises(ErroControle) as e:
        controle.servico("qualquer/coisa", "reiniciar", executar=True)
    assert e.value.status == 404
    with pytest.raises(ErroControle):
        controle.servico("paperless/webserver", "rm -rf", executar=True)


def test_previa_nao_executa(controle, docker):
    r = controle.servico("paperless/webserver", "reiniciar", executar=False)
    assert r["aviso"] is None
    assert not [p for p in docker.pedidos if p[0] == "POST"]


def test_reiniciar_servico_comum_executa_na_hora(controle, docker):
    r = controle.servico("paperless/webserver", "reiniciar", executar=True)
    assert ("POST", "/containers/c4/restart") in docker.pedidos
    assert r["agendado"] is False and r["estado_depois"] == "running"


@pytest.mark.parametrize("nome", ["servidor", "tailscale", "postgres"])
def test_servicos_do_proprio_projeto_so_reiniciam(controle, nome):
    with pytest.raises(ErroControle) as e:
        controle.servico(f"assistente/{nome}", "parar", executar=True)
    assert e.value.status == 403


def test_tailscale_reinicia_depois_com_aviso(controle, docker, agendadas):
    previa = controle.servico("assistente/tailscale", "reiniciar", executar=False)
    assert "conversa vai cair" in previa["aviso"]
    r = controle.servico("assistente/tailscale", "reiniciar", executar=True)
    assert r["agendado"] is True and len(agendadas) == 1
    assert ("POST", "/containers/c2/restart") not in docker.pedidos
    agendadas[0]()
    assert ("POST", "/containers/c2/restart") in docker.pedidos


def test_projeto_da_nathalia_avisa_e_pode_parar(controle, docker):
    r = controle.servico("assistente-nathalia/servidor", "parar", executar=False)
    assert "Nathalia" in r["aviso"]
    controle.servico("assistente-nathalia/servidor", "parar", executar=True)
    assert ("POST", "/containers/c5/stop") in docker.pedidos


def test_i7_reinicia_por_nsenter_com_comando_fixo(controle, docker, agendadas):
    r = controle.i7("reiniciar", executar=True)
    assert r["agendado"] is True and docker.criado is None
    agendadas[0]()
    assert docker.criado["Image"] == "sha256:imagem"
    assert docker.criado["Cmd"][-2:] == ["systemctl", "reboot"]
    assert docker.criado["HostConfig"]["PidMode"] == "host"
    with pytest.raises(ErroControle):
        controle.i7("formatar", executar=True)


def test_desligar_avisa_da_tomada(controle):
    assert "tomada" in controle.i7("desligar", executar=False)["aviso"]


def test_quedas_pelo_wtmpdb(tmp_path):
    db = tmp_path / "wtmp.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE wtmp(ID INTEGER PRIMARY KEY, Type INTEGER, User TEXT, Login INTEGER, Logout INTEGER)")
    us = 1_000_000
    # 2026-11-13 10:00 UTC boot que caiu; 2026-11-15 boot com desligamento normal; 2026-11-16 boot atual.
    con.executemany("INSERT INTO wtmp(Type, User, Login, Logout) VALUES (2, 'reboot', ?, ?)", [
        (1_794_564_000 * us, None), (1_794_736_000 * us, 1_794_746_000 * us), (1_794_836_000 * us, None)])
    con.execute("INSERT INTO wtmp(Type, User, Login, Logout) VALUES (3, 'leonardo', 1, 2)")
    con.commit()
    con.close()
    q = quedas(str(db), TZ)
    assert [x["tipo"] for x in q] == ["atual", "normal", "queda"]
    assert q[2]["ligou"].startswith("2026-11-13T07:00") and q[2]["voltou"].startswith("2026-11-15")
    assert quedas(str(tmp_path / "outro.db"), TZ) is None


def test_http_pede_token(controle):
    cliente = TestClient(criar_app(controle))
    assert cliente.get("/estado").status_code == 401
    assert cliente.get("/estado", headers={"Authorization": "Bearer errado"}).status_code == 401
    ok = {"Authorization": "Bearer segredo"}
    r = cliente.post("/servico", headers=ok, json={"servico": "qualquer/coisa", "acao": "reiniciar"})
    assert r.status_code == 404 and "fora da lista" in r.json()["erro"]
    r = cliente.post("/servico", headers=ok, json={"servico": "paperless/webserver", "acao": "reiniciar"})
    assert r.status_code == 200 and "agendado" not in r.json()  # sem executar=true, só prévia
    assert cliente.get("/rodar", headers=ok).status_code == 404


def test_sem_token_nao_sobe(controle):
    controle.cfg.token = ""
    with pytest.raises(SystemExit):
        criar_app(controle)


def test_postgres_proprio_reinicia_depois(controle, docker, agendadas):
    r = controle.servico("assistente/postgres", "reiniciar", executar=True)
    assert r["agendado"] is True and ("POST", "/containers/c3/restart") not in docker.pedidos


def test_sem_saber_o_projeto_proprio_recusa_e_nao_guarda(controle, docker, monkeypatch):
    monkeypatch.setenv("HOSTNAME", "desconhecido")  # o inspect falha (404 no Docker falso)
    with pytest.raises(ErroControle) as e:
        controle.servico("assistente/servidor", "parar", executar=True)
    assert e.value.status == 503
    monkeypatch.setenv("HOSTNAME", "eu")
    with pytest.raises(ErroControle) as e:
        controle.servico("assistente/servidor", "parar", executar=True)
    assert e.value.status == 403


def test_avulso_do_compose_run_fica_de_fora(controle, docker):
    avulso = _container("c9", "assistente", "servidor", estado="exited")
    avulso["Labels"]["com.docker.compose.oneoff"] = "True"
    docker.lista.append(avulso)
    controle.servico("assistente/servidor", "reiniciar", executar=True)
    assert all("c9" not in p[1] for p in docker.pedidos)
