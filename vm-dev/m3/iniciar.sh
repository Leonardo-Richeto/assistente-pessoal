#!/usr/bin/env bash
# Começa o M3 na VM: tmux "m3" com a tarefa (janela 0) e a interrupção simulada (janela 1). Depois disso o Mac
# pode fechar. Acompanhar: tmux attach -t m3 (Ctrl-b d para sair) ou ~/bin/tarefa.sh m3 --estado.
set -euo pipefail
[ -s "$HOME/.claude-token" ] || { echo "falta ~/.claude-token"; exit 1; }
tmux kill-session -t m3 2>/dev/null || true
tmux new-session -d -s m3 "$HOME/bin/tarefa.sh m3 $HOME/m3-sintetico $HOME/m3/pedido.md; bash"
tmux new-window -t m3 -n interromper "bash $HOME/m3/interromper.sh; bash"
tmux select-window -t m3:0
echo "m3 iniciado $(date +%T)"
