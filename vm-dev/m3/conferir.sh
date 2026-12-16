#!/usr/bin/env bash
# Confere o M3: um commit por passo (sem duplicar), os 6 passos e os testes passando.
set -uo pipefail
cd "$HOME/m3-sintetico"
git log --format=%s | grep -c '^passo' | sed 's/^/commits de passo: /'
dup=$(git log --format=%s | grep '^passo' | cut -d: -f1 | sort | uniq -d)
[ -z "$dup" ] && echo "duplicados: nenhum" || echo "DUPLICADOS: $dup"
for n in 1 2 3 4 5 6; do git log --format=%s | grep -q "^passo $n:" || echo "FALTA: passo $n"; done
python3 -m unittest -q 2>&1 | tail -1
cat "$HOME/tarefas/m3/tentativas.log" 2>/dev/null
