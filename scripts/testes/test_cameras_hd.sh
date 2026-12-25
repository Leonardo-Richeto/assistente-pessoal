#!/usr/bin/env bash
# Teste da cópia das gravações da câmera para o HD (Ficha 18, regra 6), sem Docker.
#   bash scripts/testes/test_cameras_hd.sh
RAIZ="$(cd "$(dirname "$0")/../.." && pwd)"
PASTA="$(mktemp -d)"
trap 'rm -rf "$PASTA"' EXIT
falhas=0
confere() {  # <descrição> <esperado> <obtido>
  if [ "$2" = "$3" ]; then echo "ok    $1"; else echo "FALHA $1"; echo "  esperado: $2"; echo "  obtido:   $3"; falhas=$((falhas + 1)); fi
}
dias() { find "$1" -mindepth 1 -maxdepth 1 -type d -exec basename {} \; | sort | tr '\n' ' '; }

H="$PASTA/cameras"; HD="$PASTA/hd/cameras"
mkdir -p "$H" "$PASTA/hd"
source "$RAIZ/scripts/testes/modelo_env_cameras.sh"
modelo_env_cameras "$RAIZ" | sed -e "s|^CAMERAS_HOME=.*|CAMERAS_HOME=$H|" -e 's|^CAMERA_IP=.*|CAMERA_IP=192.168.0.10|' \
    -e 's|^CAMERA_SENHA=.*|CAMERA_SENHA=teste|' -e "s|^PASTA_HD=.*|PASTA_HD=$HD|" -e 's|^DIAS_HD=.*|DIAS_HD=3|' > "$H/.env"
# O disco de teste pode ter menos de 100 GB livres; a proteção é testada em test_cameras_protecao.sh.
printf '\nHD_LIVRE_MINIMO_GB=0\n' >> "$H/.env"
REC="$H/gravacoes/recordings"
for d in 2026-12-17 2026-12-19 2026-12-20 2026-12-21; do
  mkdir -p "$REC/$d/10/frente" && echo "$d" > "$REC/$d/10/frente/00.00.mp4"
done
mkdir -p "$REC/lixo"
mkdir -p "$HD/recordings/2026-12-10/00/frente" "$HD/recordings/nao-e-dia"

rodar() { CAMERAS_HOME="$H" CAMERAS_HOJE=2026-12-21 CAMERAS_HD_MESMO_DISCO=1 bash "$RAIZ/cameras/scripts/copiar-hd.sh" "$@"; }

saida="$(rodar 2>&1)"; codigo=$?
confere "copia roda sem erro" "0" "$codigo"
confere "HD fica só com os 3 dias do prazo e a pasta que não é dia" "2026-12-19 2026-12-20 2026-12-21 nao-e-dia " "$(dias "$HD/recordings")"
confere "dia fora do prazo não volta ao HD" "" "$(ls "$HD/recordings" | grep 2026-12-17 || true)"
confere "o SSD não perde nada" "2026-12-17 2026-12-19 2026-12-20 2026-12-21 lixo " "$(dias "$REC")"
confere "o conteúdo chega igual" "2026-12-20" "$(cat "$HD/recordings/2026-12-20/10/frente/00.00.mp4")"
confere "log diz o que apagou" "1" "$(printf '%s\n' "$saida" | grep -c 'apagados do HD: 2026-12-10')"

echo "mudou" > "$REC/2026-12-21/10/frente/00.10.mp4"
rodar >/dev/null 2>&1
confere "rodar de novo copia o trecho novo" "mudou" "$(cat "$HD/recordings/2026-12-21/10/frente/00.10.mp4")"

# Dia encerrado e copiado não é relido; hoje e ontem são. Um dia perdido no HD volta.
campo() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$H/resultados/cameras.json" "$1"; }
confere "só o dia encerrado é marcado" "2026-12-19" "$(cat "$H/copia-hd-fechados")"
confere "resultado bom no SSD" "True cameras" "$(campo ok) $(campo nome)"
bom="$(campo ultimo_ok)"
echo "tarde" > "$REC/2026-12-20/10/frente/59.59.mp4"
saida="$(rodar 2>&1)"
confere "ontem ainda é copiado" "tarde" "$(cat "$HD/recordings/2026-12-20/10/frente/59.59.mp4")"
confere "dia fechado é pulado" "1" "$(printf '%s\n' "$saida" | grep -c 'copiados 2 dias.* 1 já fechados')"
confere "bytes novos no resultado" "6" "$(campo bytes)"
rm -rf "$HD/recordings/2026-12-19"
rodar >/dev/null 2>&1
confere "dia fechado que sumiu do HD volta" "2026-12-19" "$(cat "$HD/recordings/2026-12-19/10/frente/00.00.mp4")"
# HD fora por dias: os dias ainda não marcados entram todos na volta.
rm -f "$H/copia-hd-fechados"; rm -rf "$HD/recordings/2026-12-19/10"
rodar >/dev/null 2>&1
confere "sem a marca, copia o que falta" "2026-12-19" "$(cat "$HD/recordings/2026-12-19/10/frente/00.00.mp4")"
confere "SSD e HD iguais no prazo" "" "$(for d in 2026-12-19 2026-12-20 2026-12-21; do diff -r "$REC/$d" "$HD/recordings/$d"; done)"

sed -i.bak "s|^PASTA_HD=.*|PASTA_HD=$PASTA/sem-disco/cameras|" "$H/.env"
rodar >/dev/null 2>&1; codigo=$?
confere "HD desmontado (pasta-mãe ausente): recusa" "1" "$codigo"
confere "HD desmontado: falha gravada no SSD" "False" "$(campo ok)"
confere "HD desmontado: diz o motivo" "1" "$(campo motivo | grep -c 'não existe')"
confere "HD desmontado: guarda o último bom" "sim" "$([ "$(campo ultimo_ok)" \> "$bom" ] || [ "$(campo ultimo_ok)" = "$bom" ] && echo sim)"
confere "HD desmontado: nada criado" "1" "$([ -e "$PASTA/sem-disco" ] && echo 0 || echo 1)"

sed -i.bak "s|^PASTA_HD=.*|PASTA_HD=$HD|" "$H/.env"
saida="$(CAMERAS_HOME="$H" CAMERAS_HOJE=2026-12-21 bash "$RAIZ/cameras/scripts/copiar-hd.sh" 2>&1)"; codigo=$?
confere "HD no mesmo disco do SSD: recusa" "1" "$codigo"
confere "HD no mesmo disco do SSD: diz o motivo" "1" "$(printf '%s\n' "$saida" | grep -c 'mesmo disco')"

sed -i.bak "s|^PASTA_HD=.*|PASTA_HD=|" "$H/.env"
saida="$(rodar 2>&1)"; codigo=$?
confere "PASTA_HD vazia: não faz nada" "0 1" "$codigo $(printf '%s\n' "$saida" | grep -c 'desligada')"

sed -i.bak "s|^DIAS_HD=.*|DIAS_HD=0|" "$H/.env"
rodar >/dev/null 2>&1; codigo=$?
confere "DIAS_HD=0 é recusado" "1" "$codigo"

[ "$falhas" -eq 0 ] && echo "tudo ok" || { echo "$falhas falha(s)"; exit 1; }
