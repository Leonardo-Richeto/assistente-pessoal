#!/bin/sh
# Aceite do i7 para o assistente-pessoal (comando fixo; nunca vem da fila): suíte SQLite numa cópia, sem rede.
# Os testes com Postgres rodam na VM, durante o trabalho, e na sessão que junta o lote (docker-compose.teste.yml).
set -u
e=$(mktemp -d /tmp/aceite.XXXXXX)
cp -R . "$e/" && cd "$e/servidor" && PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1 \
    /opt/assistente/.venv/bin/python -m pytest -q -p no:cacheprovider -n 2 tests
rc=$?
cd / && rm -rf "$e"
exit $rc
