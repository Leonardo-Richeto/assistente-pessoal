#!/bin/sh
# Aceite do i7 (comando fixo; nunca vem da fila): unitários do agente numa cópia da pasta de revisão, sem rede.
# Fora: test_get_catalog_forwards_facet_filters falha na base 714aca1 (busca o catálogo na rede; 2026-12-20).
set -u
e=$(mktemp -d /tmp/aceite.XXXXXX)
cp -R . "$e/" && cd "$e" && python -m pytest -q -p no:cacheprovider -m unit tests/unit \
    --deselect tests/unit/test_tool_handlers.py::TestSimpleHandlerWiring::test_get_catalog_forwards_facet_filters
rc=$?
cd / && rm -rf "$e"
exit $rc
