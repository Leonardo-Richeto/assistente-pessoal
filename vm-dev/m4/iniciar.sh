#!/usr/bin/env bash
# M4: as 3 entregas, uma depois da outra, numa sessão tmux "m4" (acompanhar: tmux attach -t m4).
set -euo pipefail
tmux has-session -t m4 2>/dev/null && { echo "sessão m4 já existe"; exit 1; }
mkdir -p "$HOME/entregas"
for e in a b c; do cat "$HOME/m4/pedido-$e.md" "$HOME/m4/comum.md" > "$HOME/m4/completo-$e.md"; done
cmd='for e in a b c; do ~/bin/tarefa.sh m4$e ~/agente-whatsapp ~/m4/completo-$e.md || exit 1; done; echo "M4 terminou $(date +%T)"; exec bash'
tmux new-session -d -s m4 -n entregas "$cmd"
echo "m4 iniciado $(date +%T)"
