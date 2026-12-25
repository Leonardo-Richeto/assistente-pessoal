#!/usr/bin/env bash
# Cópia das gravações da câmera para o HD (Ficha 18, regra 6). O SSD guarda 2 dias de contínuo (o Frigate apaga
# sozinho); o HD guarda DIAS_HD dias (este script apaga as pastas de dia mais velhas). Roda de hora em hora
# (cameras-copiar-hd.timer). Só copia os dias dentro do prazo do HD: os trechos com pessoa ficam 30 dias no SSD e não
# voltam ao HD depois de apagados dele. Com PASTA_HD vazia, não faz nada.
# Para poupar o HD, dia encerrado e já copiado não é relido: fica em <home>/copia-hd-fechados. O resultado de cada
# rodada vai para o SSD (RESULTADOS_DIR, ver scripts/lib.sh).
#
#   CAMERAS_HOME=/srv/cameras cameras/scripts/copiar-hd.sh
source "$(dirname "$0")/comum.sh"

case "${1:-}" in -h|--help) sed -n '2,9p' "$0"; exit 0 ;; "") ;; *) falha "opção desconhecida: $1" ;; esac
descobrir_home
destino="$(valor_env PASTA_HD)"
[ -z "$destino" ] || iniciar_resultado cameras "${destino%/}"
conferir_env

[ -n "$destino" ] || { log "PASTA_HD vazia: cópia para o HD desligada."; exit 0; }
destino="${destino%/}"
dias="$(valor_env DIAS_HD)"
origem="$HOME_DIR/gravacoes/recordings"
[ -d "$origem" ] || falha "sem $origem: o Frigate já gravou?"
conferir_pasta_hd "$destino"
mkdir -p "$destino/recordings" || falha "não consegui criar $destino/recordings."
chmod 700 "$destino" "$destino/recordings"

limite="$(dia_limite_hd "$dias")" || falha "não consegui calcular o primeiro dia do HD."
# Hoje e ontem ainda podem mudar (o Frigate fecha o último trecho depois da meia-noite UTC). Dia mais velho é marcado
# depois de copiado; se a pasta dele sumir do HD (disco trocado), é copiado de novo.
aberto="$(dia_limite_hd 2)" || falha "não consegui calcular os dias ainda abertos."
fechados="$HOME_DIR/copia-hd-fechados"
touch "$fechados" || falha "não consegui gravar $fechados."
copiados=0; pulados=0; RESULTADO_BYTES=0
for dia in $(pastas_de_dia "$origem"); do
  [[ "$dia" < "$limite" ]] && continue
  # A PASTA_HD (700) protege o que está dentro. -t guarda a hora do arquivo (a conferência mede a idade da cópia
  # por ela); sem --delete: o HD fica com o que o Frigate já apagou do SSD.
  if [[ "$dia" < "$aberto" ]] && grep -qx "$dia" "$fechados" && [ -d "$destino/recordings/$dia" ]; then
    pulados=$((pulados + 1)); continue
  fi
  saida="$(LC_ALL=C rsync -rt --stats "$origem/$dia/" "$destino/recordings/$dia/")" || falha "a cópia de $dia falhou."
  novos="$(printf '%s\n' "$saida" | sed -n 's/^Total transferred file size: //p' | tr -cd '0-9')"
  RESULTADO_BYTES=$((RESULTADO_BYTES + ${novos:-0}))
  copiados=$((copiados + 1))
  if [[ "$dia" < "$aberto" ]] && ! grep -qx "$dia" "$fechados"; then
    printf '%s\n' "$dia" >>"$fechados" || falha "não consegui gravar $fechados."
  fi
done

apagados=()
for dia in $(pastas_de_dia "$destino/recordings"); do
  [[ "$dia" < "$limite" ]] || continue
  rm -rf -- "${destino:?}/recordings/$dia" || falha "não consegui apagar $destino/recordings/$dia."
  apagados+=("$dia")
done

# A marca de dia fora do prazo não serve mais.
awk -v limite="$limite" '$0 >= limite' "$fechados" >"$fechados.novo" && mv "$fechados.novo" "$fechados" \
  || falha "não consegui atualizar $fechados."

livre="$(df -Pk "$destino" | awk 'NR==2 {printf "%.0f", $4 / 1024 / 1024}')"
log "copiados $copiados dias (desde $limite, UTC), $pulados já fechados; $((RESULTADO_BYTES / 1024 / 1024)) MB novos; apagados do HD: ${apagados[*]:-nenhum}; HD com ${livre:-?} GB livres"
