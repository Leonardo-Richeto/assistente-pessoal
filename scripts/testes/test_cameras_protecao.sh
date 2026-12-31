#!/usr/bin/env bash
# Teste da proteção do HD (copiar-hd.sh) e da conferência da câmera (conferir.sh), com pastas, df e docker falsos.
#   bash scripts/testes/test_cameras_protecao.sh
RAIZ="$(cd "$(dirname "$0")/../.." && pwd)"
PASTA="$(mktemp -d)"
trap 'rm -rf "$PASTA"' EXIT
falhas=0
confere() {  # <descrição> <esperado> <obtido>
  if [ "$2" = "$3" ]; then echo "ok    $1"; else echo "FALHA $1"; echo "  esperado: $2"; echo "  obtido:   $3"; falhas=$((falhas + 1)); fi
}

H="$PASTA/cameras"; HD="$PASTA/hd/cameras"; BIN="$PASTA/bin"
REC="$H/gravacoes/recordings"
mkdir -p "$H/config" "$H/resultados" "$PASTA/hd" "$BIN" "$REC"
source "$RAIZ/scripts/testes/modelo_env_cameras.sh"
modelo_env_cameras "$RAIZ" | sed -e "s|^CAMERAS_HOME=.*|CAMERAS_HOME=$H|" -e 's|^CAMERA_IP=.*|CAMERA_IP=192.168.0.10|' \
    -e 's|^CAMERA_SENHA=.*|CAMERA_SENHA=teste|' -e "s|^PASTA_HD=.*|PASTA_HD=$HD|" -e 's|^DIAS_HD=.*|DIAS_HD=3|' > "$H/.env"
cp "$H/.env" "$PASTA/env.base"
cp "$RAIZ/cameras/deploy/config.yml" "$H/config/config.yml"

# df falso: LIVRE_GB livres em qualquer disco.
cat >"$BIN/df" <<'SH'
#!/usr/bin/env bash
echo "Filesystem 1024-blocks Used Available Capacity Mounted"
echo "falso 500000000 1 $(( ${LIVRE_GB:-200} * 1024 * 1024 )) 40% /"
SH
# docker falso: responde o que o conferir.sh pergunta. O ffprobe devolve o conteúdo do próprio trecho.
cat >"$BIN/docker" <<'SH'
#!/usr/bin/env bash
todos="$*"
case "$todos" in
  *ffprobe*) ultimo="${@: -1}"; echo "$ultimo" >>"$FALSO_HOME/sondados"; cat "$FALSO_HOME/gravacoes/${ultimo#/media/frigate/}" ;;
  *api/version*) echo "0.0-falso" ;;
  *api/stats*) echo '{"cameras": {"frente": {"camera_fps": 15}}}' ;;
  *"ps -q frigate"*) echo abc123 ;;
  "port abc123 8971/tcp") echo "127.0.0.1:8971" ;;
esac
SH
chmod +x "$BIN/df" "$BIN/docker"

rodar() {  # <script>
  PATH="$BIN:$PATH" FALSO_HOME="$H" CAMERAS_HOME="$H" CAMERAS_HOJE=2026-12-21 CAMERAS_HD_MESMO_DISCO=1 \
    bash "$RAIZ/cameras/scripts/$1" 2>&1
}
campo() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$H/resultados/$1.json" "$2"; }
existe() { [ -e "$1" ] && echo sim || echo não; }

# ---------------- copiar-hd.sh ----------------
mkdir -p "$REC/2026-12-21/10/frente" "$HD/recordings/2026-12-10"
echo novo >"$REC/2026-12-21/10/frente/00.00.mp4"
copia="$HD/recordings/2026-12-21/10/frente/00.00.mp4"

saida="$(LIVRE_GB=99 rodar copiar-hd.sh)"; codigo=$?
confere "menos de 100 GB livres: falha" "1 False" "$codigo $(campo cameras ok)"
confere "menos de 100 GB livres: motivo" "1" "$(campo cameras motivo | grep -c 'menos de 100 GB')"
confere "menos de 100 GB livres: não copia" "não" "$(existe "$copia")"
confere "menos de 100 GB livres: a poda por prazo continua" "não" "$(existe "$HD/recordings/2026-12-10")"

echo '{"setores": true}' >"$H/resultados/hd-alerta.json"
mkdir -p "$HD/recordings/2026-12-10"
saida="$(rodar copiar-hd.sh)"; codigo=$?
confere "alerta de setor: falha e não copia" "1 não" "$codigo $(existe "$copia")"
confere "alerta de setor: motivo" "1" "$(campo cameras motivo | grep -c 'setor')"
confere "alerta de setor: a poda por prazo continua" "não" "$(existe "$HD/recordings/2026-12-10")"

mkdir -p "$PASTA/central"
printf '\nRESULTADOS_DIR=%s\n' "$PASTA/central" >>"$H/.env"
echo '{"setores": true}' >"$PASTA/central/hd-alerta.json"
rm -f "$H/resultados/hd-alerta.json"
rodar copiar-hd.sh >/dev/null; codigo=$?
confere "alerta lido do RESULTADOS_DIR" "1 não" "$codigo $(existe "$copia")"
cp "$PASTA/env.base" "$H/.env"

for conteudo in '{"setores": false}' '{"setores": "true"}' 'lixo' '[true]' ''; do
  printf '%s' "$conteudo" >"$H/resultados/hd-alerta.json"
  rm -rf "$HD/recordings/2026-12-21"
  rodar copiar-hd.sh >/dev/null; codigo=$?
  confere "hd-alerta.json '$conteudo' não para a cópia" "0 sim" "$codigo $(existe "$copia")"
done
rm -f "$H/resultados/hd-alerta.json"; mkdir "$H/resultados/hd-alerta.json"
rodar copiar-hd.sh >/dev/null; codigo=$?
confere "hd-alerta.json que não é arquivo não para a cópia" "0" "$codigo"
rmdir "$H/resultados/hd-alerta.json"

LIVRE_GB=100 rodar copiar-hd.sh >/dev/null; codigo=$?
confere "exatamente 100 GB livres: copia" "0" "$codigo"
printf '\nHD_LIVRE_MINIMO_GB=300\n' >>"$H/.env"
rodar copiar-hd.sh >/dev/null; codigo=$?
confere "HD_LIVRE_MINIMO_GB do .env" "1" "$codigo"
printf 'HD_LIVRE_MINIMO_GB=muito\n' >>"$H/.env"
rodar copiar-hd.sh >/dev/null; codigo=$?
confere "HD_LIVRE_MINIMO_GB inválido é recusado" "1 1" "$codigo $(campo cameras motivo | grep -c 'número inteiro')"
cp "$PASTA/env.base" "$H/.env"

# ---------------- conferir.sh ----------------
bom='{"streams": [{"codec_type": "video"}, {"codec_type": "audio", "nb_frames": "156"}], "format": {"duration": "10.0"}}'
trecho() {  # <nome> <conteúdo> <minutos atrás>
  printf '%s' "$2" >"$REC/2026-12-21/10/frente/$1"
  python3 -c 'import os,sys,time; t = time.time() - 60 * int(sys.argv[2]); os.utime(sys.argv[1], (t, t))' \
    "$REC/2026-12-21/10/frente/$1" "$3"
}
limpar() { rm -f "$REC/2026-12-21/10/frente/"*.mp4 "$H/sondados"; }
conferir() { saida="$(rodar conferir.sh)"; codigo=$?; }
achou() { printf '%s\n' "$saida" | grep -c "PROBLEMA: $1"; }
# Sem HD na conferência: a cópia tem teste próprio acima.
sed -i.bak 's|^PASTA_HD=.*|PASTA_HD=|' "$H/.env"

limpar
for n in 1 2 3 4 5; do trecho "0$n.00.mp4" "$bom" $((10 - n)); done
conferir
confere "trechos bons: conferência ok" "0 True" "$codigo $(campo camera-conferencia ok)"
confere "amostra: primeiro, meio e último" "01.00.mp4 03.00.mp4 05.00.mp4 " \
  "$(sed 's|.*/||' "$H/sondados" | tr '\n' ' ')"

for caso in "4.0 audio 1" "5.0 audio 0" "15.0 audio 0" "86400 audio 1"; do
  set -- $caso
  limpar; trecho 01.00.mp4 "${bom/10.0/$1}" 5
  conferir
  confere "duração de $1 s" "$3 $3" "$codigo $(achou '.*com duração de')"
done

ultimo_bom="$(campo camera-conferencia ultimo_ok)"
limpar; trecho 01.00.mp4 '{"streams": [{"codec_type": "video"}], "format": {"duration": "10.0"}}' 5
conferir
confere "sem áudio: falha" "1 1" "$codigo $(achou '.*sem áudio')"
confere "falha grava o resultado e guarda o último bom" "False $ultimo_bom" \
  "$(campo camera-conferencia ok) $(campo camera-conferencia ultimo_ok)"
confere "falha grava o motivo" "1" "$(campo camera-conferencia motivo | grep -c 'sem áudio')"

for caso in "1 1" "49 1" "50 0"; do
  set -- $caso
  limpar; trecho 01.00.mp4 "${bom/156/$1}" 5
  conferir
  confere "áudio com $1 pacotes em 10 s" "$2 $2" "$codigo $(achou '.*áudio falho')"
done

limpar; trecho 01.00.mp4 'quebrado' 5
conferir
confere "trecho ilegível: falha" "1 1" "$codigo $(achou '.*não pôde ser lido')"

limpar; trecho 01.00.mp4 "$bom" 5; trecho 02.00.mp4 'pela metade' 0
conferir
confere "trecho ainda sendo gravado fica fora da amostra" "0" "$codigo"

limpar; trecho 01.00.mp4 "$bom" 5; trecho 02.00.mp4 'velho' 90
conferir
confere "trecho de mais de 1 h fica fora da amostra" "0" "$codigo"

printf '\nLIMITE_GRAVACOES_GB=x\n' >>"$H/.env"
conferir
confere "falha antes da conferência também é gravada" "1 False" "$codigo $(campo camera-conferencia ok)"

[ "$falhas" -eq 0 ] && echo "tudo ok" || { echo "$falhas falha(s)"; exit 1; }
