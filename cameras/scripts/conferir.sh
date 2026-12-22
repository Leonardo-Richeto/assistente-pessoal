#!/usr/bin/env bash
# Conferência da câmera (Ficha 18, regra 7). Sai com erro se achar: Frigate fora do ar; câmera sem imagem; última
# gravação com mais de 10 min; porta além da 8971 ou fora do loopback e do IP de casa; config.yml diferente do
# repositório; gravações acima de LIMITE_GRAVACOES_GB; disco acima de 85%. Com PASTA_HD (regra 6): cópia mais nova no
# HD com mais de 130 min, mais pastas de dia que DIAS_HD ou HD acima de 90%.
#
#   CAMERAS_HOME=/srv/cameras cameras/scripts/conferir.sh
source "$(dirname "$0")/comum.sh"

case "${1:-}" in -h|--help) sed -n '2,6p' "$0"; exit 0 ;; "") ;; *) falha "opção desconhecida: $1" ;; esac
descobrir_home
conferir_env

erros=0
problema() { echo "$NOME_SCRIPT: PROBLEMA: $*"; erros=1; }

versao="$(api version)"
[ -n "$versao" ] || problema "o Frigate não responde (docker compose logs frigate)."
fps="$(api stats | python3 -c '
import json, sys
try:
    print(json.load(sys.stdin)["cameras"]["frente"]["camera_fps"])
except Exception:
    pass' 2>/dev/null)"
python3 -c "import sys; sys.exit(0 if float('${fps:-0}') > 0 else 1)" || problema "a câmera não manda imagem (camera_fps=${fps:-?}): IP, senha ou câmera desligada."
m="$(minutos_ultima_gravacao)"
[ -n "$m" ] && [ "$m" -le 10 ] || problema "última gravação com ${m:-mais de 1440} min (limite 10)."
cmp -s "$CAMERAS_APP/deploy/config.yml" "$HOME_DIR/config/config.yml" \
  || problema "config.yml do Frigate diferente do repositório (mudado pela tela?): rode o preparar.sh."
kb="$(du -sk "$HOME_DIR/gravacoes" 2>/dev/null | cut -f1)"; kb="${kb:-0}"
gb=$(( kb / 1024 / 1024 ))
limite_gb="$(valor_env LIMITE_GRAVACOES_GB)"
[ "$kb" -le $(( limite_gb * 1024 * 1024 )) ] || problema "gravações com $gb GB (teto $limite_gb GB, Ficha 18 regra 7)."
uso="$(df -P "$HOME_DIR/gravacoes" | awk 'NR==2 {gsub("%", "", $5); print $5}')"
limite="${CAMERAS_LIMITE_DISCO:-85}"  # só para teste num disco já cheio (Mac)
[ -n "$uso" ] && [ "$uso" -le "$limite" ] || problema "disco com ${uso:-?}% de uso (limite $limite%)."
linha="$(conferir_porta)" || { echo "$NOME_SCRIPT: PROBLEMA: $linha"; erros=1; }
hd="$(valor_env PASTA_HD)"; hd="${hd%/}"
linha_hd="HD desligado"
if [ -n "$hd" ]; then
  if [ -d "$hd/recordings" ]; then
    mh="$(minutos_ultima_gravacao "$hd/recordings")"
    [ -n "$mh" ] && [ "$mh" -le 130 ] || problema "cópia mais nova no HD com ${mh:-mais de 1440} min (limite 130): cameras-copiar-hd rodou?"
    nd="$(pastas_de_dia "$hd/recordings" | grep -c .)"
    [ "$nd" -le "$(valor_env DIAS_HD)" ] || problema "HD com $nd dias de gravação (prazo $(valor_env DIAS_HD), Ficha 18 regra 6)."
    uh="$(df -P "$hd" | awk 'NR==2 {gsub("%", "", $5); print $5}')"
    [ -n "$uh" ] && [ "$uh" -le 90 ] || problema "HD com ${uh:-?}% de uso (limite 90%)."
    gh="$(du -sk "$hd/recordings" | awk '{print int($1 / 1024 / 1024)}')"
    linha_hd="HD $nd dias, $gh GB, cópia há ${mh:-?} min, disco ${uh:-?}%"
  else
    problema "sem $hd/recordings: a cópia para o HD nunca rodou."
  fi
fi
log "frigate ${versao:-?}; câmera ${fps:-?} fps; última gravação há ${m:-?} min; gravações $gb GB; disco ${uso:-?}%; $linha_hd; $linha"
[ "$erros" -eq 0 ] || { aviso "Ficha 18 violada (veja acima)."; exit 1; }
log "ok"
