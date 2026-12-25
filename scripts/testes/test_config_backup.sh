#!/usr/bin/env bash
# Teste da configuração que mora ao lado do .env (empacotar_config e restaurar_config, scripts/lib.sh), sem Docker.
#   bash scripts/testes/test_config_backup.sh
source "$(dirname "$0")/../lib.sh"

RAIZ="$(mktemp -d)"
trap 'rm -rf "$RAIZ"' EXIT
falhas=0
confere() {  # <descrição> <esperado> <obtido>
  if [ "$2" = "$3" ]; then echo "ok    $1"; else echo "FALHA $1"; echo "  esperado: $2"; echo "  obtido:   $3"; falhas=$((falhas + 1)); fi
}

mkdir -p "$RAIZ/a/data" "$RAIZ/b" "$RAIZ/vazia" "$RAIZ/mal/sub"
echo compose >"$RAIZ/a/compose.fila.yml"; echo token >"$RAIZ/a/fila.env"; echo bot >"$RAIZ/a/telegram.env"
echo principal >"$RAIZ/a/.env"; echo velho >"$RAIZ/a/fila.env.antes-b3"; echo x >"$RAIZ/a/data/outro.env"

empacotar_config "$RAIZ/a" "$RAIZ/c.tar"
confere "leva só o compose e os .env ao lado" "compose.fila.yml fila.env telegram.env" "$(tar -tf "$RAIZ/c.tar" | paste -sd' ' -)"

echo "já estava" >"$RAIZ/b/telegram.env"
restaurar_config "$RAIZ/c.tar" "$RAIZ/b"
confere "restaura o que falta" "compose token" "$(cat "$RAIZ/b/compose.fila.yml" "$RAIZ/b/fila.env" | paste -sd' ' -)"
confere "não troca o que existe" "já estava" "$(cat "$RAIZ/b/telegram.env")"
confere "segredo fica 600" "600" "$(stat -c %a "$RAIZ/b/fila.env" 2>/dev/null || stat -f %Lp "$RAIZ/b/fila.env")"

empacotar_config "$RAIZ/vazia" "$RAIZ/v.tar"
confere "sem configuração, sem tar" "0 não" "$? $([ -e "$RAIZ/v.tar" ] && echo sim || echo não)"

echo x >"$RAIZ/mal/sub/x.env"; tar -C "$RAIZ/mal" -cf "$RAIZ/mal.tar" sub/x.env
restaurar_config "$RAIZ/mal.tar" "$RAIZ/b"
confere "recusa nome com pasta" "1" "$?"

[ "$falhas" -eq 0 ] && echo "test_config_backup: tudo ok" || { echo "test_config_backup: $falhas falha(s)"; exit 1; }
