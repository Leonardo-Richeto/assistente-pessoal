#!/usr/bin/env bash
# Cópia das gravações da câmera para o HD (Ficha 18, regra 6). O SSD guarda 2 dias de contínuo (o Frigate apaga
# sozinho); o HD guarda DIAS_HD dias (este script apaga as pastas de dia mais velhas). Roda de hora em hora
# (cameras-copiar-hd.timer). Só copia os dias dentro do prazo do HD: os trechos com pessoa ficam 30 dias no SSD e não
# voltam ao HD depois de apagados dele. Com PASTA_HD vazia, não faz nada.
#
#   CAMERAS_HOME=/srv/cameras cameras/scripts/copiar-hd.sh
source "$(dirname "$0")/comum.sh"

case "${1:-}" in -h|--help) sed -n '2,7p' "$0"; exit 0 ;; "") ;; *) falha "opção desconhecida: $1" ;; esac
descobrir_home
conferir_env

destino="$(valor_env PASTA_HD)"
[ -n "$destino" ] || { log "PASTA_HD vazia: cópia para o HD desligada."; exit 0; }
destino="${destino%/}"
dias="$(valor_env DIAS_HD)"
origem="$HOME_DIR/gravacoes/recordings"
[ -d "$origem" ] || falha "sem $origem: o Frigate já gravou?"
conferir_pasta_hd "$destino"
mkdir -p "$destino/recordings" || falha "não consegui criar $destino/recordings."
chmod 700 "$destino" "$destino/recordings"

limite="$(dia_limite_hd "$dias")" || falha "não consegui calcular o primeiro dia do HD."
copiados=0
for dia in $(pastas_de_dia "$origem"); do
  [[ "$dia" < "$limite" ]] && continue
  # A PASTA_HD (700) protege o que está dentro. -t guarda a hora do arquivo (a conferência mede a idade da cópia
  # por ela); sem --delete: o HD fica com o que o Frigate já apagou do SSD.
  rsync -rt "$origem/$dia/" "$destino/recordings/$dia/" || falha "a cópia de $dia falhou."
  copiados=$((copiados + 1))
done

apagados=()
for dia in $(pastas_de_dia "$destino/recordings"); do
  [[ "$dia" < "$limite" ]] || continue
  rm -rf -- "${destino:?}/recordings/$dia" || falha "não consegui apagar $destino/recordings/$dia."
  apagados+=("$dia")
done

gb="$(du -sk "$destino/recordings" | awk '{printf "%.1f", $1 / 1024 / 1024}')"
log "copiados $copiados dias (desde $limite, UTC); apagados do HD: ${apagados[*]:-nenhum}; HD com $gb GB de gravação"
