#!/usr/bin/env bash
# Cria o repositório sintético do M3 na VM (apaga só ~/m3-sintetico e ~/tarefas/m3, se existirem).
set -euo pipefail
rm -rf "$HOME/m3-sintetico" "$HOME/tarefas/m3"
mkdir -p "$HOME/m3-sintetico" && cd "$HOME/m3-sintetico"
git init -q && git config user.name "Claude na VM" && git config user.email "vm-dev@localhost"
printf '"""Funções do teste M3."""\n' > contas.py
printf 'import unittest\n\nimport contas  # noqa: F401\n' > test_contas.py
git add . && git commit -q -m "base"
echo "pronto: $HOME/m3-sintetico"
