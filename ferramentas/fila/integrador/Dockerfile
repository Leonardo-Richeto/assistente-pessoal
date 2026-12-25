# Integrador da fila no i7: pega o trabalho, empacota a base, passa à VM, recebe a volta, roda o aceite e conclui.
# Um ambiente por projeto: o do agente é o Python da imagem; o do assistente fica em /opt/assistente (Python 3.12).
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS assistente
COPY --from=ghcr.io/astral-sh/uv:0.9@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /usr/local/bin/uv
WORKDIR /opt/assistente
COPY assistente/pyproject.toml assistente/uv.lock ./
ENV UV_PYTHON_INSTALL_DIR=/opt/assistente/python UV_LINK_MODE=copy
RUN uv sync --frozen --no-install-project --managed-python --python 3.12

FROM python:3.11.16-slim@sha256:da047cb8f9d1d98e5c070f5300ba9f7274e33b8fc0e5be5ed88740aed1b95ba9
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY requirements.lock requirements-test.lock /tmp/
RUN cd /tmp && python -m pip install --no-cache-dir --require-hashes -r requirements-test.lock && rm /tmp/*.lock
COPY --from=assistente /opt/assistente /opt/assistente
COPY --chmod=0755 cliente_mac.py unidade.py canal.py integrador.sh aceite_fila.py aceite-*.sh /app/
# 986 = integrador (token e estado); 987 = aceite, que roda o código das entregas.
RUN mkdir -p /estado /pedidos /respostas && chown 986:986 /estado /pedidos && chown 987:987 /respostas \
    && chmod 0700 /estado && chmod 0755 /pedidos /respostas
USER 986:986
ENTRYPOINT ["/bin/sh", "/app/integrador.sh"]
