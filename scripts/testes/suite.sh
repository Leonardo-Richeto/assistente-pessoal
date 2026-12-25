#!/usr/bin/env bash
# Entrada do contêiner de testes (docker-compose.teste.yml): copia o repositório, prepara os bancos e roda o comando.
#   TEST_DATABASE_URL      banco dos testes de lógica (cada teste recria as tabelas)
#   ASSISTENTE_PG_RASCUNHO banco `teste_*` já migrado (GRANTs, gatilhos e concorrência)
set -euo pipefail
mkdir /tmp/e
tar -C /repo --exclude=.git --exclude=.venv --exclude=.env --exclude=__pycache__ --exclude=.pytest_cache -cf - . | tar -C /tmp/e -xf -
cd /tmp/e/servidor
python - <<'PY'
import os
from sqlalchemy import create_engine, text
motor = create_engine(os.environ["URL_BASE_TESTE"] + "/teste_pg", isolation_level="AUTOCOMMIT")
with motor.connect() as cx:
    # Do modelo teste_pg, que o 01-papeis.sh preparou com os papéis e privilégios padrão do deploy.
    # O nome teste_logica_gwN / teste_rascunho_gwN é de um processo do pytest-xdist (tests/conftest.py).
    for nome in cx.scalars(text("SELECT datname FROM pg_database WHERE datname ~ '^teste_(logica|rascunho)'")).all():
        cx.execute(text(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)'))
    for nome in ("teste_logica", "teste_rascunho"):
        cx.execute(text(f"CREATE DATABASE {nome} TEMPLATE teste_pg"))
PY
export TEST_DATABASE_URL="$URL_BASE_TESTE/teste_logica" ASSISTENTE_PG_RASCUNHO="$URL_BASE_TESTE/teste_rascunho"
DATABASE_URL_MIGRACAO="$ASSISTENTE_PG_RASCUNHO" alembic upgrade head >/tmp/alembic.log 2>&1 || { cat /tmp/alembic.log; exit 1; }
exec "$@"
