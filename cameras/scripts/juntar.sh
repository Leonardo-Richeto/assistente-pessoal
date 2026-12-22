#!/usr/bin/env bash
# Junta num mp4 as gravações de um intervalo, na hora de Brasília, do SSD e do HD (Ficha 18, regra 6). O painel do
# Frigate só mostra o que está no SSD (2 dias); para os dias do HD use este script. Copia vídeo e áudio sem converter,
# com o ffmpeg da imagem do Frigate, num container sem rede.
#
#   CAMERAS_HOME=/srv/cameras cameras/scripts/juntar.sh 2026-12-20 14:00 15:30
#
# Se o áudio do intervalo estiver quebrado, sai só com o vídeo (aviso no log).
# Saída: <PASTA_HD>/exportados/frente-20261220-1400-1530.mp4 (sem HD: <CAMERAS_HOME>/exportados). Para o Mac:
#   scp <usuario>@i7:<caminho do mp4> ~/Downloads/
source "$(dirname "$0")/comum.sh"

case "${1:-}" in -h|--help|"") sed -n '2,10p' "$0"; exit 0 ;; esac
[ $# -eq 3 ] || falha "uso: juntar.sh AAAA-MM-DD HH:MM HH:MM (hora de Brasília)."
data="$1"; ini="$2"; fim="$3"
descobrir_home
conferir_env

ssd="$HOME_DIR/gravacoes/recordings"
hd="$(valor_env PASTA_HD)"; hd="${hd%/}"
if [ -n "$hd" ]; then saida="$hd/exportados"; hd_rec="$hd/recordings"; else saida="$HOME_DIR/exportados"; hd_rec=""; fi
mkdir -p "$saida" && chmod 700 "$saida" || falha "não consegui criar $saida."

nome="frente-${data//-/}-${ini//:/}-${fim//:/}.mp4"
lista="$(mktemp "$saida/.lista-XXXXXX")"
trap 'rm -f "$lista"' EXIT

# Lista os trechos de 10 s do intervalo (pastas em UTC), sem repetir o que está nos dois discos (fica o do SSD).
quantos="$(python3 - "$data" "$ini" "$fim" "$ssd" "$hd_rec" "$lista" <<'PY'
import datetime, pathlib, sys
from zoneinfo import ZoneInfo
data, ini, fim, ssd, hd, lista = sys.argv[1:]
br, utc = ZoneInfo("America/Sao_Paulo"), datetime.timezone.utc
try:
    a = datetime.datetime.fromisoformat(f"{data} {ini}").replace(tzinfo=br).astimezone(utc)
    b = datetime.datetime.fromisoformat(f"{data} {fim}").replace(tzinfo=br).astimezone(utc)
except ValueError:
    sys.exit("data ou hora inválida (AAAA-MM-DD HH:MM)")
if b <= a:
    sys.exit("o fim precisa ser depois do início (no mesmo dia)")
a -= datetime.timedelta(seconds=10)  # o trecho que começou antes e cobre o início
achados = {}
h = a.replace(minute=0, second=0, microsecond=0)
while h < b:
    rel = pathlib.Path(h.strftime("%Y-%m-%d")) / h.strftime("%H") / "frente"
    for raiz, dentro in ((hd, "/hd"), (ssd, "/ssd")):  # o SSD por último: vence a repetição
        if not raiz or not (pathlib.Path(raiz) / rel).is_dir():
            continue
        for f in (pathlib.Path(raiz) / rel).glob("*.mp4"):
            try:
                mm, ss = f.stem.split(".")
                t = h.replace(minute=int(mm), second=int(ss))
            except ValueError:
                continue
            if a <= t < b:
                achados[t] = f"{dentro}/{rel}/{f.name}"
    h += datetime.timedelta(hours=1)
with open(lista, "w") as saida:
    for t in sorted(achados):
        saida.write(f"file '{achados[t]}'\n")
print(len(achados))
PY
)" || falha "não consegui listar as gravações."
[ "$quantos" -gt 0 ] || falha "nenhuma gravação de $data entre $ini e $fim (o HD guarda $(valor_env DIAS_HD) dias)."

imagem="$(grep -m1 -Eo 'ghcr.io/blakeblackshear/frigate:[^ ]+' "$CAMERAS_APP/docker-compose.yml")"
montagens=(-v "$ssd:/ssd:ro" -v "$saida:/saida" -v "$lista:/lista.txt:ro")
[ -z "$hd_rec" ] || montagens+=(-v "$hd_rec:/hd:ro")
ff() {  # <programa do ffmpeg> <argumentos...>
  local prog="$1"; shift
  docker run --rm --network none --user "$(id -u):$(id -g)" "${montagens[@]}" \
    --entrypoint "/usr/lib/ffmpeg/7.0/bin/$prog" "$imagem" -hide_banner -loglevel error "$@"
}
juntar() {  # [-map ...]
  ff ffmpeg -y -f concat -safe 0 -i /lista.txt "$@" -c copy -movflags +faststart "/saida/$nome" || falha "o ffmpeg falhou."
}
log "juntando $quantos trechos de 10 s em $saida/$nome"
juntar
# Quando a câmera perde o áudio, o trecho fica com um pacote de áudio de hora quebrada e o mp4 sai com dias de
# duração (visto em 2026-12-21). Nesse caso, refaz só com o vídeo.
duracao="$(ff ffprobe -show_entries format=duration -of csv=p=0 "/saida/$nome" | cut -d. -f1)"
if [ "${duracao:-0}" -gt $(( quantos * 10 * 2 )) ]; then
  aviso "áudio com hora quebrada no intervalo (mp4 com ${duracao} s): refazendo só com o vídeo."
  juntar -map 0:v
fi
chmod 600 "$saida/$nome"
log "pronto: $saida/$nome ($(du -h "$saida/$nome" | cut -f1))"
