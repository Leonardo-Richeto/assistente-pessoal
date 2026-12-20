# Integrador da fila no i7: pega o trabalho, empacota a base, passa à VM, recebe a volta, roda o aceite e conclui.
FROM python:3.11.16-slim@sha256:da047cb8f9d1d98e5c070f5300ba9f7274e33b8fc0e5be5ed88740aed1b95ba9
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY requirements.lock requirements-test.lock /tmp/
RUN cd /tmp && python -m pip install --no-cache-dir --require-hashes -r requirements-test.lock && rm /tmp/*.lock
COPY --chmod=0755 cliente_mac.py unidade.py canal.py integrador.sh aceite.sh /app/
RUN mkdir -p /estado && chown 986:986 /estado && chmod 0700 /estado
USER 986:986
ENTRYPOINT ["/bin/sh", "/app/integrador.sh"]
