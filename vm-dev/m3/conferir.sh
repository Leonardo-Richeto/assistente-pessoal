#!/usr/bin/env bash
# Confere o M3: um commit por passo (sem duplicar), os 6 passos e os testes passando.
set -uo pipefail
cd "$HOME/m3-sintetico"
# O log vai para uma variável: com pipefail, grep -q fecha o pipe e o git log falha (SIGPIPE).
log=$(git log --format=%s)
grep -c '^passo' <<<"$log" | sed 's/^/commits de passo: /'
dup=$(grep '^passo' <<<"$log" | cut -d: -f1 | sort | uniq -d)
[ -z "$dup" ] && echo "duplicados: nenhum" || echo "DUPLICADOS: $dup"
for n in 1 2 3 4 5 6; do grep -q "^passo $n:" <<<"$log" || echo "FALTA: passo $n"; done
python3 -m unittest -q 2>&1 | tail -1
cat "$HOME/tarefas/m3/tentativas.log" 2>/dev/null
