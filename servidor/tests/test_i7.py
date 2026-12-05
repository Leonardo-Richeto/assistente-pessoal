"""Ferramentas do i7 (Ficha 23), com o cliente MCP em memória, SQLite e o controle falso (MockTransport)."""

import json
import os

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from assistente import servidor as srv
from assistente.config import Config
from assistente.db import Bancos
from assistente.i7 import ClienteControle, criar_servidor_i7
from assistente.modelos import Auditoria, Base


class ControleFalso:
    def __init__(self):
        self.pedidos: list[tuple[str, str, dict]] = []
        self.falhar_execucao = False

    def __call__(self, req: httpx2.Request) -> httpx2.Response:
        assert req.headers["authorization"] == "Bearer t"
        corpo = json.loads(req.content) if req.content else {}
        self.pedidos.append((req.method, req.url.path, corpo))
        if req.url.path == "/estado":
            return httpx2.Response(200, json={"host": {"cpu_por_cento": 5.0}, "containers": [], "alertas": [],
                                              "quedas": []})
        if req.url.path == "/logs":
            return httpx2.Response(200, json={"servico": req.url.params["servico"], "linhas": ["oi"]})
        if req.url.path == "/servico":
            if corpo["servico"] == "assistente/tailscale" and corpo["acao"] == "parar":
                return httpx2.Response(403, json={"erro": "assistente/tailscale só reinicia"})
            if corpo["servico"] == "nao/existe":
                return httpx2.Response(404, json={"erro": "serviço fora da lista"})
            if corpo["executar"] and self.falhar_execucao:
                return httpx2.Response(502, json={"erro": "o Docker respondeu 500"})
            aviso = "a conversa vai cair" if corpo["servico"] == "assistente/tailscale" else None
            r = {"servico": corpo["servico"], "acao": corpo["acao"], "aviso": aviso}
            if corpo["executar"]:
                r.update(agendado=aviso is not None, estado_depois=None if aviso else "running")
            return httpx2.Response(200, json=r)
        if req.url.path == "/i7":
            r = {"acao": corpo["acao"], "aviso": "só volta pela tomada"}
            if corpo["executar"]:
                r["agendado"] = True
            return httpx2.Response(200, json=r)
        return httpx2.Response(404, json={"erro": "rota"})


@pytest.fixture
def url(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'teste.db'}"
    engine = create_engine(url)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return url


@pytest.fixture
def controle():
    return ControleFalso()


@pytest.fixture
def servidor(url, controle):
    cliente = ClienteControle("http://controle:8090", "t", transporte=httpx2.MockTransport(controle))
    return criar_servidor_i7(cliente, Bancos.de_urls(url, url))


async def chamar(servidor, nome, **args):
    async with Client(servidor) as c:
        return (await c.call_tool(nome, args)).data


def auditoria(url):
    with Session(create_engine(url)) as s:
        return [(a.ferramenta, a.tabela, a.acao, a.dados) for a in s.scalars(select(Auditoria).order_by(Auditoria.id))]


async def test_consultar_servidor_e_logs(servidor, url):
    assert (await chamar(servidor, "consultar_servidor"))["host"]["cpu_por_cento"] == 5.0
    r = await chamar(servidor, "consultar_logs_servico", servico="paperless/webserver", linhas=10)
    assert r["linhas"] == ["oi"]
    assert auditoria(url) == []


async def test_logs_recusa_mais_de_200_linhas(servidor):
    with pytest.raises(ToolError):
        await chamar(servidor, "consultar_logs_servico", servico="paperless/webserver", linhas=1000)


async def test_sem_confirmar_so_mostra(servidor, controle, url):
    r = await chamar(servidor, "controlar_servico", servico="paperless/webserver", acao="reiniciar")
    assert r["id"] is None and r["confirmacao"].endswith("Confirma?")
    assert all(p[2].get("executar") is False for p in controle.pedidos)
    assert auditoria(url) == []


async def test_confirmar_executa_e_audita(servidor, url):
    r = await chamar(servidor, "controlar_servico", servico="paperless/webserver", acao="reiniciar",
                     motivo="não abre", confirmar=True)
    assert "agora está running" in r["confirmacao"]
    assert auditoria(url) == [("controlar_servico", "i7", "ok", {
        "servico": "paperless/webserver", "acao": "reiniciar", "motivo": "não abre", "agendado": False,
        "estado_depois": "running"})]


async def test_tailscale_traz_aviso_e_parar_e_negado(servidor, url):
    r = await chamar(servidor, "controlar_servico", servico="assistente/tailscale", acao="reiniciar")
    assert "conversa vai cair" in r["confirmacao"]
    with pytest.raises(ToolError, match="só reinicia"):
        await chamar(servidor, "controlar_servico", servico="assistente/tailscale", acao="parar", confirmar=True)
    assert auditoria(url)[-1][:3] == ("controlar_servico", "i7", "negado")


async def test_servico_fora_da_lista_grava_negado(servidor, url):
    with pytest.raises(ToolError):
        await chamar(servidor, "controlar_servico", servico="nao/existe", acao="reiniciar")
    assert auditoria(url)[-1][2] == "negado"


async def test_acao_fora_da_lista_nem_chega_ao_controle(servidor, controle):
    with pytest.raises(ToolError):
        await chamar(servidor, "controlar_servico", servico="paperless/webserver", acao="apagar", confirmar=True)
    assert controle.pedidos == []


async def test_falha_do_docker_grava_erro(servidor, controle, url):
    controle.falhar_execucao = True
    with pytest.raises(ToolError):
        await chamar(servidor, "controlar_servico", servico="paperless/webserver", acao="parar", confirmar=True)
    assert auditoria(url)[-1][2] == "erro"


async def test_controlar_i7(servidor, url):
    r = await chamar(servidor, "controlar_i7", acao="desligar")
    assert "tomada" in r["confirmacao"] and r["id"] is None
    r = await chamar(servidor, "controlar_i7", acao="reiniciar", confirmar=True)
    assert r["id"] is not None and "conversa vai cair" in r["confirmacao"]
    assert auditoria(url)[-1][:3] == ("controlar_i7", "i7", "ok")


async def test_so_aparece_com_controle_url(monkeypatch, tmp_path):
    """Ficha 23, regra: na instância da Nathalia (sem CONTROLE_URL), as ferramentas do i7 não aparecem."""
    base = dict(database_url_leitura=f"sqlite:///{tmp_path / 'a.db'}", database_url_escrita=f"sqlite:///{tmp_path / 'a.db'}",
                auth_desativada=True, _env_file=None)
    async with Client(srv.criar_app(Config(**base))) as c:
        nomes = {t.name for t in await c.list_tools()}
    assert not nomes & {"consultar_servidor", "controlar_servico", "controlar_i7"}
    com = Config(**base, controle_url="http://controle:8090", controle_token="t")
    async with Client(srv.criar_app(com)) as c:
        nomes = {t.name for t in await c.list_tools()}
    assert {"consultar_servidor", "consultar_logs_servico", "controlar_servico", "controlar_i7"} <= nomes


async def test_controle_fora_do_ar_com_confirmar_grava_erro(url):
    def fora(req):
        raise httpx2.ConnectError("sem rota")
    servidor = criar_servidor_i7(ClienteControle("http://controle:8090", "t", transporte=httpx2.MockTransport(fora)),
                                 Bancos.de_urls(url, url))
    with pytest.raises(ToolError):
        await chamar(servidor, "controlar_servico", servico="paperless/webserver", acao="parar")
    assert auditoria(url) == []  # só prévia: nada a registrar
    with pytest.raises(ToolError):
        await chamar(servidor, "controlar_servico", servico="paperless/webserver", acao="parar", confirmar=True)
    assert auditoria(url)[-1][2] == "erro"
