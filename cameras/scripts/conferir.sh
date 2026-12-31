#!/usr/bin/env bash
# Conferência da câmera (Ficha 18, regra 7). Sai com erro se achar: Frigate fora do ar; câmera sem imagem; última
# gravação com mais de 10 min; porta além da 8971 ou fora do loopback e do IP de casa; config.yml diferente do
# repositório; gravações acima de LIMITE_GRAVACOES_GB; disco acima de 85%. Com PASTA_HD (regra 6): cópia mais nova no
# HD com mais de 130 min, mais pastas de dia que DIAS_HD ou HD acima de 90%. Numa amostra de 3 trechos da última hora:
# duração fora de 5 a 15 s, sem áudio ou com áudio falho (menos de 5 pacotes por segundo; o normal é ~15).
# O resultado vai para <RESULTADOS_DIR>/camera-conferencia.json.
#
#   CAMERAS_HOME=/srv/cameras cameras/scripts/conferir.sh
source "$(dirname "$0")/comum.sh"

case "${1:-}" in -h|--help) sed -n '2,8p' "$0"; exit 0 ;; "") ;; *) falha "opção desconhecida: $1" ;; esac
descobrir_home
hd="$(valor_env PASTA_HD)"; hd="${hd%/}"
iniciar_resultado camera-conferencia "$hd"
conferir_env

erros=0
problemas=""
problema() { echo "$NOME_SCRIPT: PROBLEMA: $*"; erros=1; problemas="${problemas:+$problemas; }$*"; }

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
linha="$(conferir_porta)" || problema "$linha"

# Amostra: o primeiro, o do meio e o último trecho da última hora. O de menos de 1 min pode estar sendo gravado; sem
# trecho nenhum, quem acusa é a idade da última gravação, acima.
amostra="$(find "$HOME_DIR/gravacoes/recordings" -name '*.mp4' -mmin -60 -mmin +1 2>/dev/null | sort \
  | awk '{t[NR] = $0} END {if (NR) print t[1]; if (NR > 2) print t[int((NR + 1) / 2)]; if (NR > 1) print t[NR]}')"
trechos=0
while IFS= read -r arquivo; do
  [ -n "$arquivo" ] || continue
  trechos=$((trechos + 1))
  rel="${arquivo#"$HOME_DIR/gravacoes/"}"
  # ffprobe da imagem do Frigate (mesmo caminho do juntar.sh). Sem </dev/null, o exec engoliria a lista do laço.
  defeito="$(dc exec -T frigate /usr/lib/ffmpeg/7.0/bin/ffprobe -v error \
    -show_entries format=duration:stream=codec_type,nb_frames -of json "/media/frigate/$rel" </dev/null 2>/dev/null \
    | python3 -I -c '
import json, sys
try:
    dados = json.load(sys.stdin)
    duracao = float(dados["format"]["duration"])
    audio = [int(s.get("nb_frames") or 0) for s in dados["streams"] if s.get("codec_type") == "audio"]
except Exception:
    print("não pôde ser lido pelo ffprobe")
else:
    defeitos = [] if 5 <= duracao <= 15 else [f"com duração de {duracao:.0f} s (esperado 5 a 15)"]
    if not audio:
        defeitos.append("sem áudio")
    elif max(audio) < 5 * min(duracao, 15):
        defeitos.append(f"com áudio falho ({max(audio)} pacotes)")
    print(" e ".join(defeitos))')"
  [ -z "$defeito" ] || problema "trecho $rel $defeito."
done <<<"$amostra"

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
log "frigate ${versao:-?}; câmera ${fps:-?} fps; última gravação há ${m:-?} min; gravações $gb GB; disco ${uso:-?}%; $trechos trechos conferidos; $linha_hd; $linha"
[ "$erros" -eq 0 ] || { ULTIMA_FALHA="$problemas"; aviso "Ficha 18 violada (veja acima)."; exit 1; }
log "ok"
