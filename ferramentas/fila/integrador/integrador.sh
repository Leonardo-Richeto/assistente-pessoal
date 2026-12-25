#!/bin/sh
# Laço do integrador: um `passo` a cada 10 s; registra só quando o resultado muda.
set -eu
umask 077
mkdir -p /tmp/fila
printf '%s\n' "$FILA_TOKEN" > /tmp/fila/token
unset FILA_TOKEN
python3 - <<PY > /tmp/fila/i7.json
import json, os
# Lista fixa: projeto novo entra aqui, com a base em /base/<nome> e o aceite em /app/aceite-<nome>.sh.
# O teste só pede: quem roda o código da entrega é o contêiner `aceite-fila`, sem token e sem /estado.
projetos = {n: {"repo": f"/base/{n}", "teste": ["python3", "-B", "/app/aceite_fila.py", "pedir", n]}
            for n in ("agente-whatsapp", "assistente-pessoal") if os.path.isdir(f"/base/{n}")}
print(json.dumps({"titular": os.environ["FILA_TITULAR"], "projetos": projetos,
  "token": "/tmp/fila/token", "socket": "/fila/run/porta.sock",
  "pasta": "/estado", "destino": "vm-dev", "exigir_teste_vm": True}))
PY
anterior=
while :; do
    r=$(python3 -B /app/cliente_mac.py --config /tmp/fila/i7.json passo 2>&1 | tail -1) || true
    if [ "$r" != "$anterior" ]; then echo "$(date +%FT%T) $r"; anterior="$r"; fi
    sleep 10
done
