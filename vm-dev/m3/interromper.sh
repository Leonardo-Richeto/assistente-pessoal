#!/usr/bin/env bash
# Interrupção simulada: quando o commit do passo 3 aparece, mata o Claude (SIGKILL, como queda de energia), espera
# 20 s e roda a mesma tarefa de novo na janela 0, que retoma a sessão.
set -uo pipefail
echo "esperando o commit do passo 3..."
until git -C "$HOME/m3-sintetico" log --format=%s | grep -q '^passo 3:'; do sleep 5; done
sleep 5
echo "$(date +%T) matando o Claude"; pkill -KILL -f '/.local/bin/claude' || pkill -KILL -f 'claude -p'
sleep 20
tmux send-keys -t m3:0 C-c
tmux respawn-pane -k -t m3:0 "$HOME/bin/tarefa.sh m3 $HOME/m3-sintetico $HOME/m3/pedido.md; bash"
echo "$(date +%T) retomada pedida"
