"""Ferramentas da rede de casa (Ficha 19), com o cliente MCP em memória, SQLite e um AdGuard falso (MockTransport)."""

import json
import os
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from assistente import servidor as srv
from assistente.config import Config
from assistente.db import Bancos
from assistente.modelos import Auditoria, Base
from assistente.rede import ClienteAdGuard, criar_servidor_rede, normalizar_dominio

TZ = ZoneInfo("America/Sao_Paulo")


class AdGuardFalso:
    """Responde as rotas que rede.py usa e guarda as regras do dono."""

    def __init__(self):
        self.regras = ["# regra do painel", "||antigo.com^"]
        self.pedidos: list[tuple[str, str, dict]] = []
        self.falhar = False
        self.falhar_em: str | None = None  # só esta rota falha

    def __call__(self, req: httpx2.Request) -> httpx2.Response:
        caminho = req.url.path.removeprefix("/control/")
        self.pedidos.append((req.method, caminho, dict(req.url.params)))
        assert req.headers["authorization"].startswith("Basic ")
        if self.falhar or caminho == self.falhar_em:
            return httpx2.Response(500, text="erro")
        if caminho == "stats":
            return httpx2.Response(200, json={
                "num_dns_queries": 1000, "num_blocked_filtering": 150, "num_replaced_safebrowsing": 5,
                "top_clients": [{"10.9.9.30": 600}, {"10.9.9.31": 400}],
                "top_queried_domains": [{"example.com": 300}], "top_blocked_domains": [{"doubleclick.net": 90}]})
        if caminho == "clients":
            return httpx2.Response(200, json={"auto_clients": [{"ip": "10.9.9.30", "name": "iphone-leonardo"}],
                                              "clients": []})
        if caminho == "querylog":
            dados = [
                {"time": "2026-12-03T13:00:00Z", "client": "10.9.9.30", "question": {"name": "doubleclick.net"},
                 "reason": "FilteredBlackList"},
                {"time": "2026-12-03T12:59:00Z", "client": "10.9.9.31", "question": {"name": "example.com"},
                 "reason": "NotFilteredNotFound"},
            ]
            return httpx2.Response(200, json={"data": dados})
        if caminho == "filtering/status":
            return httpx2.Response(200, json={"enabled": True, "user_rules": list(self.regras)})
        if caminho == "filtering/set_rules":
            self.regras = json.loads(req.content)["rules"]
            return httpx2.Response(200)
        return httpx2.Response(404)


@pytest.fixture
def url(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'teste.db'}"
    engine = create_engine(url)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return url


@pytest.fixture
def adguard():
    return AdGuardFalso()


@pytest.fixture
def servidor(url, adguard):
    cliente = ClienteAdGuard("http://adguard:3000", "u", "s", transporte=httpx2.MockTransport(adguard))
    return criar_servidor_rede(cliente, Bancos.de_urls(url, url), TZ)


async def chamar(servidor, nome, **args):
    async with Client(servidor) as c:
        return (await c.call_tool(nome, args)).data


def auditoria(url):
    with Session(create_engine(url)) as s:
        return [(a.ferramenta, a.acao, a.dados) for a in s.scalars(select(Auditoria).order_by(Auditoria.id))]


async def test_consultar_rede_resume_com_nomes(servidor, adguard):
    r = await chamar(servidor, "consultar_rede", dias=7)
    assert (r["consultas"], r["bloqueadas"], r["por_cento_bloqueado"]) == (1000, 155, 15.5)
    assert r["aparelhos_mais_ativos"][0] == {"nome": "iphone-leonardo", "consultas": 600}
    assert r["dominios_mais_bloqueados"] == [{"nome": "doubleclick.net", "consultas": 90}]
    assert ("GET", "stats", {"recent": str(7 * 86_400_000)}) in adguard.pedidos


async def test_consultar_rede_recusa_mais_de_7_dias(servidor):
    with pytest.raises(ToolError):
        await chamar(servidor, "consultar_rede", dias=30)


async def test_consultar_dns_so_bloqueadas_e_por_aparelho(servidor, adguard):
    r = await chamar(servidor, "consultar_dns", aparelho="iphone-leonardo")
    assert [c["dominio"] for c in r["consultas"]] == ["doubleclick.net"]
    c = r["consultas"][0]
    assert c["bloqueada"] and c["aparelho"] == "iphone-leonardo" and c["momento"].startswith("2026-12-03T10:00")
    # Sem domínio, a busca no AdGuard vai pelo IP do aparelho.
    assert adguard.pedidos[-1][2]["search"] == "10.9.9.30"
    await chamar(servidor, "consultar_dns", so_bloqueadas=True)
    assert adguard.pedidos[-1][2]["response_status"] == "blocked"


async def test_bloquear_pede_confirmacao_antes(servidor, adguard, url):
    r = await chamar(servidor, "bloquear_dominio", dominio="https://www.TikTok.com/para-voce")
    assert r["id"] is None and r["confirmacao"].endswith("Confirma?")
    assert "||tiktok.com^" not in adguard.regras
    assert auditoria(url) == []


async def test_bloquear_e_desfazer(servidor, adguard, url):
    r = await chamar(servidor, "bloquear_dominio", dominio="tiktok.com", motivo="distração", confirmar=True)
    assert adguard.regras == ["# regra do painel", "||antigo.com^", "||tiktok.com^"]
    assert r["confirmacao"].endswith("Desfazer?")
    linhas = auditoria(url)
    assert linhas == [("bloquear_dominio", "bloquear",
                       {"dominio": "tiktok.com", "regra": "||tiktok.com^", "motivo": "distração"})]
    d = await chamar(servidor, "desfazer_regra_dns", id=r["id"])
    assert "Desfeito" in d["confirmacao"]
    assert adguard.regras == ["# regra do painel", "||antigo.com^"]
    assert auditoria(url)[-1][1] == "desfazer_regra"
    # Desfazer de novo não muda nada.
    assert "já estava desfeita" in (await chamar(servidor, "desfazer_regra_dns", id=r["id"]))["confirmacao"]


async def test_liberar_e_regra_contraria(servidor, adguard):
    r = await chamar(servidor, "liberar_dominio", dominio="banco.com.br", confirmar=True)
    assert "@@||banco.com.br^" in adguard.regras
    with pytest.raises(ToolError, match=f"desfazer_regra_dns id {r['id']}"):
        await chamar(servidor, "bloquear_dominio", dominio="banco.com.br", confirmar=True)
    # Regra posta pelo painel: o assistente não tira.
    with pytest.raises(ToolError, match="painel"):
        await chamar(servidor, "liberar_dominio", dominio="antigo.com", confirmar=True)


async def test_bloquear_de_novo_nao_duplica(servidor, adguard, url):
    await chamar(servidor, "bloquear_dominio", dominio="tiktok.com", confirmar=True)
    r = await chamar(servidor, "bloquear_dominio", dominio="tiktok.com", confirmar=True)
    assert r["id"] is None and adguard.regras.count("||tiktok.com^") == 1
    assert len(auditoria(url)) == 1


async def test_adguard_fora_nao_grava_auditoria(servidor, adguard, url):
    adguard.falhar = True
    with pytest.raises(ToolError, match="AdGuard"):
        await chamar(servidor, "bloquear_dominio", dominio="tiktok.com", confirmar=True)
    assert auditoria(url) == []


async def test_set_rules_falha_desfaz_a_auditoria(servidor, adguard, url):
    """A linha da auditoria fica dentro da transação: se o AdGuard recusar a regra, ela não fica."""
    adguard.falhar_em = "filtering/set_rules"
    with pytest.raises(ToolError, match="AdGuard"):
        await chamar(servidor, "bloquear_dominio", dominio="tiktok.com", confirmar=True)
    assert auditoria(url) == []


async def test_desfazer_id_antigo_nao_tira_a_regra_nova(servidor, adguard):
    primeira = await chamar(servidor, "bloquear_dominio", dominio="tiktok.com", confirmar=True)
    await chamar(servidor, "desfazer_regra_dns", id=primeira["id"])
    segunda = await chamar(servidor, "bloquear_dominio", dominio="tiktok.com", confirmar=True)
    r = await chamar(servidor, "desfazer_regra_dns", id=primeira["id"])
    assert "já estava desfeita" in r["confirmacao"]
    assert "||tiktok.com^" in adguard.regras
    assert "Desfeito" in (await chamar(servidor, "desfazer_regra_dns", id=segunda["id"]))["confirmacao"]


async def test_desfazer_id_que_nao_e_regra(servidor):
    with pytest.raises(ToolError, match="Não achei"):
        await chamar(servidor, "desfazer_regra_dns", id=999)


@pytest.mark.parametrize("texto", ["", "localhost", "10.9.9.1", "*.tiktok.com", "tik tok.com", "a..com", "-a.com", "com.br", "co.uk"])
def test_dominio_invalido(texto):
    with pytest.raises(ToolError):
        normalizar_dominio(texto)


def test_dominio_normalizado():
    assert normalizar_dominio("HTTPS://www.YouTube.com:443/shorts/") == "youtube.com"
    assert normalizar_dominio("m.facebook.com.") == "m.facebook.com"
    assert normalizar_dominio("loja.com.br") == "loja.com.br"


async def test_so_monta_com_adguard_configurado(url):
    """Ficha 19, regra 7: sem ADGUARD_URL (instância da Nathalia), as ferramentas da rede não aparecem."""
    base = dict(database_url_leitura=url, database_url_escrita=url, auth_desativada=True,
                public_base_url="http://localhost:8000")
    async with Client(srv.criar_app(Config(**base))) as c:
        nomes = {t.name for t in await c.list_tools()}
    assert not nomes & {"consultar_rede", "bloquear_dominio"}
    com = Config(**base, adguard_url="http://adguard:3000", adguard_usuario="u", adguard_senha="s")
    async with Client(srv.criar_app(com)) as c:
        nomes = {t.name for t in await c.list_tools()}
    assert {"consultar_rede", "consultar_dns", "bloquear_dominio", "liberar_dominio", "desfazer_regra_dns"} <= nomes
