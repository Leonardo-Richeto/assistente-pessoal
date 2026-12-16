#!/usr/bin/env bash
# Confere o M4: commits das entregas, árvore limpa, nada enviado, relatórios e tentativas.
set -uo pipefail
cd "$HOME/agente-whatsapp"
base=$(cat "$HOME/m4/base.txt")
echo "commits desde a base:"; git log --format='  %h %s' "$base"..HEAD
log=$(git log --format=%s "$base"..HEAD)
for p in "M4-a" "M4-b" "M4-c"; do n=$(grep -c "^$p" <<<"$log"); echo "$p: $n commit(s)"; done
echo "árvore: $(git status --porcelain | wc -l) arquivo(s) sem commit"
echo "remotos: $(git remote | tr '\n' ' ')  (push: nenhum; não há credencial)"
for e in a b c; do
  echo "--- m4$e"; cat "$HOME/tarefas/m4$e/tentativas.log" 2>/dev/null
  "$HOME/bin/tarefa.sh" "m4$e" --estado 2>/dev/null | head -2
  [ -s "$HOME/entregas/m4$e.md" ] && echo "relatório: ok" || echo "relatório: FALTA"
done
docker ps --format '{{.Names}}' | grep -c . | sed 's/^/containers rodando: /'
