#!/usr/bin/env bash
# Teste do resultado das cópias no SSD (scripts/lib.sh) e do exportar.sh com falha, sem Docker.
#   bash scripts/testes/test_resultado.sh
RAIZ="$(cd "$(dirname "$0")/../.." && pwd)"
PASTA="$(mktemp -d)"
trap 'rm -rf "$PASTA"' EXIT
falhas=0
confere() {  # <descrição> <esperado> <obtido>
  if [ "$2" = "$3" ]; then echo "ok    $1"; else echo "FALHA $1"; echo "  esperado: $2"; echo "  obtido:   $3"; falhas=$((falhas + 1)); fi
}
campo() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$1" "$2"; }

rodar() {  # <corpo do script>, com a lib carregada e HOME_DIR de teste
  bash -c "source '$RAIZ/scripts/lib.sh'; HOME_DIR='$PASTA/home'; ENV_FILE='$PASTA/home/.env'; $1" >/dev/null 2>&1
}
mkdir -p "$PASTA/home" "$PASTA/destino"; : >"$PASTA/home/.env"
R="$PASTA/home/resultados/x.json"

rodar "iniciar_resultado x '$PASTA/destino'; RESULTADO_BYTES=42; exit 0"
confere "sucesso" "True 42 None" "$(campo "$R" ok) $(campo "$R" bytes) $(campo "$R" motivo)"
bom="$(campo "$R" ultimo_ok)"
rodar "iniciar_resultado x '$PASTA/destino'; falha 'motivo \"com\" aspas'"; codigo=$?
confere "falha mantém o código de saída" "1" "$codigo"
confere "falha grava o motivo e guarda o último bom" "False motivo \"com\" aspas $bom" \
  "$(campo "$R" ok) $(campo "$R" motivo) $(campo "$R" ultimo_ok)"
rodar "iniciar_resultado x '$PASTA/nao-existe'; exit 3"
confere "destino ausente: sem disco, com o código" "None terminou com código 3" "$(campo "$R" disco) $(campo "$R" motivo)"
echo 'lixo' >"$R"
rodar "iniciar_resultado x '$PASTA/destino'; exit 0"
confere "arquivo estragado é refeito" "True" "$(campo "$R" ok)"
echo "RESULTADOS_DIR=$PASTA/central" >"$PASTA/home/.env"
rodar "iniciar_resultado x '$PASTA/destino'; exit 0"
confere "RESULTADOS_DIR do .env" "True" "$(campo "$PASTA/central/x.json" ok)"
echo "RESULTADOS_DIR=$PASTA/home/.env/impossivel" >"$PASTA/home/.env"
rodar "iniciar_resultado x '$PASTA/destino'; exit 0"
confere "sem onde gravar: a cópia não falha" "0" "$?"
confere "nada temporário sobra" "" "$(find "$PASTA" -name '.resultado-*')"

# Os três exportar.sh: falha antes de qualquer Docker (chave do age vazia) fica registrada só no backup diário.
for caso in "assistente ASSISTENTE_HOME . scripts" "paperless PAPERLESS_HOME paperless paperless/scripts" "fotos FOTOS_HOME fotos fotos/scripts"; do
  set -- $caso
  h="$PASTA/$1"; mkdir -p "$h"
  sed -E -e "s|^$2=.*|$2=$h|" -e 's#^([A-Z_]*(SENHA|DBPASS|PASSWORD|KEY|BASE_URL|PROVEDOR)[A-Z_]*)=.*#\1=x1#' \
    -e 's|^COMPOSE_PROFILES=.*|COMPOSE_PROFILES=|' "$RAIZ/$3/.env.example" >"$h/.env"
  env "$2=$h" bash "$RAIZ/$4/exportar.sh" >/dev/null 2>&1
  confere "$1: pacote avulso não registra" "não" "$([ -e "$h/resultados" ] && echo sim || echo não)"
  env "$2=$h" bash "$RAIZ/$4/exportar.sh" --retencao >/dev/null 2>&1
  confere "$1: backup diário com falha registra" "False" "$(campo "$h/resultados/$1.json" ok)"
  echo "      motivo: $(campo "$h/resultados/$1.json" motivo)"
done

[ "$falhas" -eq 0 ] && echo "tudo ok" || { echo "$falhas falha(s)"; exit 1; }
