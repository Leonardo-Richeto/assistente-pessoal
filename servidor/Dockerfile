# Alvos: `teste` (suíte, docker-compose.teste.yml) e `producao` (o padrão, por ser o último).
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS base

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_TOOL_BIN_DIR=/usr/local/bin \
    UV_TOOL_DIR=/opt/uv-tools \
    PATH="/app/.venv/bin:$PATH"

# Node só para o MCP do vault (mcpvault é um pacote npm). git: commit por escrita e histórico do vault (2b.4).
# util-linux: nsenter, que o controle (Ficha 23) usa para reiniciar e desligar o host.
RUN apt-get update \
 && apt-get install -y --no-install-recommends nodejs npm git util-linux \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.9@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /usr/local/bin/uv

# Peças prontas com versão fixada. Para atualizar: leia o changelog e mude aqui.
RUN npm install -g @bitbonsai/mcpvault@0.16.0 \
 && uv tool install paperless-mcp==0.1.0

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Suíte: as dependências de teste e o código montado de fora (o .dockerignore tira os testes da imagem).
FROM base AS teste
# rsync: os testes de shell da câmera copiam de verdade (tests/test_scripts_camera.py).
RUN apt-get update \
 && apt-get install -y --no-install-recommends rsync \
 && rm -rf /var/lib/apt/lists/*
RUN uv sync --frozen --no-install-project
ENV PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1
RUN useradd --create-home --uid 1000 assistente
USER assistente
ENTRYPOINT ["bash", "/repo/scripts/testes/suite.sh"]
CMD ["pytest", "-q", "-n", "auto", "--maxprocesses", "4"]

FROM base AS producao
COPY . .
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 1000 assistente
# Estado do login (clientes registrados e tokens, cifrados com a JWT_SIGNING_KEY). O compose monta
# um volume aqui para o rebuild não derrubar o conector. A pasta nasce do usuário para o volume herdar.
ENV FASTMCP_HOME=/home/assistente/.local/share/fastmcp
# Sem consulta ao PyPI na subida (o banner do FastMCP checa versão nova). Valores: stable, prerelease, off.
ENV FASTMCP_CHECK_FOR_UPDATES=off
RUN mkdir -p "$FASTMCP_HOME" && chown -R assistente:assistente /home/assistente/.local
USER assistente

EXPOSE 8000
CMD ["assistente"]
