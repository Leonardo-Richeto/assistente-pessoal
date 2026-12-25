import os
import time

import fastmcp
import pytest

# O SQLite devolve datas sem fuso, lidas no fuso da máquina: a VM e os contêineres estão em UTC.
os.environ["TZ"] = "America/Sao_Paulo"
time.tzset()


def _banco_do_processo():
    """Com pytest-xdist e Postgres, cada processo usa cópias próprias dos bancos: os testes recriam as tabelas.

    Roda na importação, antes de os módulos de teste lerem as variáveis."""
    processo = os.environ.get("PYTEST_XDIST_WORKER")
    if not processo:
        return
    from sqlalchemy import create_engine, make_url, text
    for variavel in ("TEST_DATABASE_URL", "ASSISTENTE_PG_RASCUNHO"):
        url = os.environ.get(variavel, "")
        if not url.startswith("postgresql"):
            continue
        origem = make_url(url)
        nome = f"{origem.database}_{processo}"
        motor = create_engine(origem.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with motor.connect() as cx:
            cx.execute(text(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)'))
            cx.execute(text(f'CREATE DATABASE "{nome}" TEMPLATE "{origem.database}"'))
        motor.dispose()
        os.environ[variavel] = origem.set(database=nome).render_as_string(hide_password=False)


_banco_do_processo()


@pytest.fixture(autouse=True)
def _fastmcp_home_temporario(tmp_path, monkeypatch):
    """O OAuthProxy grava clientes e tokens em settings.home; nos testes, fica numa pasta temporária."""
    monkeypatch.setattr(fastmcp.settings, "home", tmp_path / "fastmcp")
