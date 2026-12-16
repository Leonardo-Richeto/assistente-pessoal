#!/usr/bin/env bash
# Roda uma tarefa do Claude Code na VM, sem terminal, e deixa o progresso legível pelo celular (M3 do piloto).
#
#   tarefa.sh <nome> <pasta do repo> <arquivo do pedido>   # começa ou retoma
#   tarefa.sh <nome> --estado                              # o que está acontecendo
#
# Rode dentro do tmux (tmux new -s <nome> ...). Se o processo morrer, rode de novo o mesmo comando: ele retoma a
# mesma sessão do Claude e pede para conferir o git antes de seguir, em vez de começar do zero.
# Limites da VM, não do prompt: sem credencial do GitHub (sem push), sem chave da OpenAI ou do WAHA, sem rede de casa.
set -euo pipefail
nome="${1:?nome da tarefa}"; dir="$HOME/tarefas/$nome"; mkdir -p "$dir"

estado() {
  python3 - "$dir" <<'PY'
import json, os, sys, time
d = sys.argv[1]; f = os.path.join(d, "eventos.jsonl")
if not os.path.exists(f):
    print("sem eventos ainda"); sys.exit()
ferramentas, ultima, fim = 0, "", None
for linha in open(f, encoding="utf-8", errors="replace"):
    try: e = json.loads(linha)
    except ValueError: continue
    if e.get("type") == "assistant":
        for b in e.get("message", {}).get("content", []):
            if b.get("type") == "tool_use":
                ferramentas += 1; ultima = b.get("name", "")
    if e.get("type") == "result":
        fim = e
idade = int(time.time() - os.path.getmtime(f))
print(f"tarefa={os.path.basename(d)} ferramentas={ferramentas} ultima={ultima} sem_novidade_ha={idade}s")
if fim:
    print(f"resultado={'erro' if fim.get('is_error') else 'ok'} turnos={fim.get('num_turns')}")
    print((fim.get("result") or "")[-600:])
PY
}

if [ "${2:-}" = "--estado" ]; then estado; exit 0; fi
repo="${2:?pasta do repo}"; pedido="${3:?arquivo do pedido}"
[ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] || { [ -f "$HOME/.claude-token" ] && export CLAUDE_CODE_OAUTH_TOKEN="$(tr -d '[:space:]' < "$HOME/.claude-token")"; }
[ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] || { echo "falta ~/.claude-token"; exit 1; }
cd "$repo"
if [ -s "$dir/sessao.txt" ]; then
  echo "$(date +%FT%T) retomada" >> "$dir/tentativas.log"
  texto="A tarefa foi interrompida. Antes de qualquer mudança, confira git log, git status e os testes. Não refaça o que já está em commit; siga do primeiro passo que falta."
  args=(--resume "$(cat "$dir/sessao.txt")")
else
  echo "$(date +%FT%T) início" >> "$dir/tentativas.log"
  texto="$(cat "$pedido")"; args=()
fi
"$HOME/.local/bin/claude" -p "$texto" "${args[@]}" --output-format stream-json --verbose \
  --dangerously-skip-permissions < /dev/null >> "$dir/eventos.jsonl" 2>> "$dir/erros.log" &
pid=$!
# Guarda o id da sessão assim que ele aparece (primeiro evento), para a retomada.
for _ in $(seq 1 60); do
  sid=$(grep -m1 -o '"session_id":"[^"]*"' "$dir/eventos.jsonl" 2>/dev/null | tail -1 | cut -d'"' -f4 || true)
  [ -n "$sid" ] && { [ -s "$dir/sessao.txt" ] || echo "$sid" > "$dir/sessao.txt"; break; }
  sleep 1
done
while kill -0 "$pid" 2>/dev/null; do clear; date +%T; estado; sleep 15; done
wait "$pid" || true
clear; estado
