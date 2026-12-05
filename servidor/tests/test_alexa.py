"""Alexa como saída (Ficha 21), com o cliente MCP em memória, SQLite e um Home Assistant falso (MockTransport)."""

import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from assistente import servidor as srv
from assistente.alexa import ClienteHomeAssistant, criar_servidor_alexa, em_silencio
from assistente.config import Config
from assistente.db import Bancos
from assistente.modelos import Auditoria, Base

TZ = ZoneInfo("America/Sao_Paulo")


class HomeAssistantFalso:
    def __init__(self):
        self.pedidos: list[tuple[str, dict]] = []
        self.falhar = False
        self.demorar = False

    def __call__(self, req: httpx2.Request) -> httpx2.Response:
        assert req.headers["authorization"] == "Bearer token-falso"
        if self.demorar:
            raise httpx2.ReadTimeout("demorou", request=req)
        if self.falhar:
            return httpx2.Response(500, text="erro")
        self.pedidos.append((req.url.path, json.loads(req.content)))
        return httpx2.Response(200, json=[])


class Relogio:
    def __init__(self):
        self.agora = datetime(2026, 12, 4, 15, 0, tzinfo=TZ)

    def __call__(self):
        return self.agora


@pytest.fixture
def url(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'teste.db'}"
    engine = create_engine(url)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return url


@pytest.fixture
def ha():
    return HomeAssistantFalso()


@pytest.fixture
def relogio():
    return Relogio()


@pytest.fixture
def servidor(url, ha, relogio):
    cliente = ClienteHomeAssistant("http://homeassistant:8123", "token-falso", "alexa_media_echo_dot",
                                   "media_player.echo_dot", transporte=httpx2.MockTransport(ha))
    return criar_servidor_alexa(cliente, Bancos.de_urls(url, url), TZ, agora=relogio)


async def chamar(servidor, nome, **args):
    async with Client(servidor) as c:
        return (await c.call_tool(nome, args)).data


def auditoria(url):
    with Session(create_engine(url)) as s:
        return [(a.ferramenta, a.acao, a.dados) for a in s.scalars(select(Auditoria).order_by(Auditoria.id))]


async def test_falar_anuncia_e_audita(servidor, ha, url):
    r = await chamar(servidor, "falar_na_alexa", texto="  A pizza chega\nem 10 minutos ")
    assert r["confirmacao"] == "Falei na Alexa." and r["id"]
    assert ha.pedidos == [("/api/services/notify/alexa_media_echo_dot",
                           {"message": "A pizza chega em 10 minutos", "data": {"type": "announce"}})]
    assert auditoria(url) == [("falar_na_alexa", "falar", {"texto": "A pizza chega em 10 minutos"})]


async def test_falar_aceita_valor_em_dinheiro(servidor, ha):
    # Leonardo, 2026-12-04: a Alexa pode falar valores (Ficha 21, regra 2).
    await chamar(servidor, "falar_na_alexa", texto="Você gastou R$ 42,90 no mercado hoje")
    assert ha.pedidos[0][1]["message"] == "Você gastou R$ 42,90 no mercado hoje"


async def test_falar_aceita_horario_e_numero_sem_centavos(servidor, ha):
    await chamar(servidor, "falar_na_alexa", texto="Reunião às 14:30, sala 3, na vida real")
    assert len(ha.pedidos) == 1


@pytest.mark.parametrize("hora,silencio", [(22, True), (23, True), (3, True), (6, True), (7, False), (21, False)])
def test_horario_de_silencio(hora, silencio):
    assert em_silencio(datetime(2026, 12, 4, hora, 0, tzinfo=TZ)) is silencio


async def test_silencio_recusa_falar_e_tocar_mas_nao_parar(servidor, ha, relogio, url):
    relogio.agora = datetime(2026, 12, 4, 23, 0, tzinfo=TZ)
    for nome, args in (("falar_na_alexa", {"texto": "oi"}), ("tocar_na_alexa", {"pedido": "jazz"})):
        with pytest.raises(ToolError, match="silêncio"):
            await chamar(servidor, nome, **args)
    assert ha.pedidos == []
    await chamar(servidor, "parar_alexa")
    assert ha.pedidos == [("/api/services/media_player/media_pause", {"entity_id": "media_player.echo_dot"})]
    relogio.agora = datetime(2026, 12, 5, 7, 0, tzinfo=TZ)
    await chamar(servidor, "falar_na_alexa", texto="bom dia")
    assert len(ha.pedidos) == 2


async def test_tocar_usa_o_servico_pedido(servidor, ha, url):
    r = await chamar(servidor, "tocar_na_alexa", pedido="jazz para estudar", servico="spotify")
    assert r["confirmacao"] == "Tocando na Alexa: jazz para estudar."
    assert ha.pedidos == [("/api/services/media_player/play_media",
                           {"entity_id": "media_player.echo_dot", "media_content_id": "jazz para estudar",
                            "media_content_type": "SPOTIFY"})]
    await chamar(servidor, "tocar_na_alexa", pedido="rock")
    assert ha.pedidos[-1][1]["media_content_type"] == "AMAZON_MUSIC"
    assert [a[1] for a in auditoria(url)] == ["tocar", "tocar"]


@pytest.mark.parametrize("nome,args,acao", [("falar_na_alexa", {"texto": "teste"}, "falar"),
                                            ("tocar_na_alexa", {"pedido": "jazz"}, "tocar"),
                                            ("parar_alexa", {}, "parar")])
async def test_home_assistant_fora_audita_tentativa_e_erro(servidor, ha, url, nome, args, acao):
    ha.falhar = True
    with pytest.raises(ToolError, match="HTTP 500") as erro:
        await chamar(servidor, nome, **args)
    assert "homeassistant:8123" not in str(erro.value)  # URL interna não vaza
    linhas = auditoria(url)
    assert [l[1] for l in linhas] == [acao, "erro"]


async def test_timeout_avisa_que_o_som_pode_ter_saido(servidor, ha, url):
    ha.demorar = True
    with pytest.raises(ToolError, match="pode ter saído"):
        await chamar(servidor, "falar_na_alexa", texto="teste")
    assert [l[1] for l in auditoria(url)] == ["falar", "erro"]


async def test_sem_ha_url_as_ferramentas_nao_aparecem(url):
    cfg = Config(_env_file=None, database_url_leitura=url, database_url_escrita=url, auth_desativada=True)
    async with Client(srv.criar_app(cfg)) as c:
        nomes = {t.name for t in await c.list_tools()}
    assert not nomes & {"falar_na_alexa", "tocar_na_alexa", "parar_alexa"}


async def test_com_ha_url_as_ferramentas_aparecem(url):
    cfg = Config(database_url_leitura=url, database_url_escrita=url, auth_desativada=True,
                 ha_url="http://homeassistant:8123", ha_token="t", ha_alexa_aviso="alexa_media_echo_dot",
                 ha_alexa_player="media_player.echo_dot")
    async with Client(srv.criar_app(cfg)) as c:
        nomes = {t.name for t in await c.list_tools()}
    assert {"falar_na_alexa", "tocar_na_alexa", "parar_alexa"} <= nomes
