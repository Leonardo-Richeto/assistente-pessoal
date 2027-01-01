"""Ferramentas locais (locais.py): módulos fora do repositório, montados por pasta."""

from fastmcp import Client
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from assistente import servidor as srv
from assistente.config import Config
from assistente.modelos import Auditoria, Base

MODULO = """
from fastmcp import FastMCP
LEITURAS = {"ler_local"}
ESCRITAS = {"agir_local"}
def criar(bancos, env):
    if env.get("LOCAL_DESLIGADO"):
        return None
    m = FastMCP("local")
    @m.tool
    def ler_local() -> str:
        "Lê."
        return "li"
    @m.tool
    def agir_local() -> str:
        "Age."
        return "agi"
    return m
"""


def config(tmp_path, pasta):
    url = f"sqlite:///{tmp_path / 'a.db'}"
    Base.metadata.create_all(create_engine(url))
    return Config(database_url_leitura=url, database_url_escrita=url, auth_desativada=True, _env_file=None,
                  ferramentas_locais=str(pasta))


async def nomes(cfg):
    async with Client(srv.criar_app(cfg)) as c:
        return {t.name for t in await c.list_tools()}


async def test_monta_a_pasta_e_ignora_modulo_quebrado(tmp_path):
    pasta = tmp_path / "locais"
    pasta.mkdir()
    (pasta / "bom.py").write_text(MODULO)
    (pasta / "quebrado.py").write_text("raise RuntimeError('x')")
    cfg = config(tmp_path, pasta)
    assert {"ler_local", "agir_local"} <= await nomes(cfg)
    async with Client(srv.criar_app(cfg)) as c:
        assert (await c.call_tool("ler_local")).data == "li"
    with Session(create_engine(cfg.database_url_leitura)) as s:  # leitura conhecida não entra na auditoria
        assert s.scalars(select(Auditoria)).all() == []


async def test_sem_pasta_ou_desligada_nao_monta(tmp_path, monkeypatch):
    assert "ler_local" not in await nomes(config(tmp_path, ""))
    assert "ler_local" not in await nomes(config(tmp_path, tmp_path / "nao-existe"))
    (tmp_path / "bom.py").write_text(MODULO)
    monkeypatch.setenv("LOCAL_DESLIGADO", "1")
    assert "ler_local" not in await nomes(config(tmp_path, tmp_path))
