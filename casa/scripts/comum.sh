#!/usr/bin/env bash
# Funções comuns dos scripts da casa (PLANO 12.3). Não roda sozinho: `source "$(dirname "$0")/comum.sh"`.
# Reaproveita scripts/lib.sh do assistente (log, esperar_saudavel, valor_env) e troca o `dc` pelo compose de casa/.
#
# Onde fica o estado: CASA_HOME (variável de ambiente, obrigatória). Nunca adivinha.

source "$(dirname "${BASH_SOURCE[0]}")/../../scripts/lib.sh"

CASA_APP="$APP/casa"

# Alexa Media Player (Ficha 21): versão e hash fixos, sem HACS. Para atualizar: leia as notas da versão em
# https://github.com/alandtse/alexa_media_player/releases, troque os três juntos (sha256sum do alexa_media.zip)
# e rode casa/scripts/preparar.sh.
AMP_VERSAO="5.24.0"
AMP_URL="https://github.com/alandtse/alexa_media_player/releases/download/v$AMP_VERSAO/alexa_media.zip"
AMP_SHA256="f6ca55cc13588e9d084addbcf9858657a134dcda00b46045e9d9a072ebe932b8"

descobrir_home() {
  [ -n "${CASA_HOME:-}" ] || falha "defina CASA_HOME=<pasta do estado da casa> (ex.: /srv/casa)."
  HOME_DIR="$(absoluto "$CASA_HOME")"
  HOME_DIR="${HOME_DIR%/}"
  ENV_FILE="$HOME_DIR/.env"
}

OBRIGATORIAS=(CASA_HOME COMPOSE_PROJECT_NAME PORTA_PAINEL_HOST)

e_ip_local() { [[ "$1" =~ ^(10|172|192)\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; }

conferir_env() {
  [ -f "$ENV_FILE" ] || falha "sem $ENV_FILE. Copie casa/.env.example para lá e preencha."
  local faltam=() vazias=() chave
  while IFS= read -r chave; do
    tem_chave_env "$chave" || faltam+=("$chave")
  done < <(grep -E '^[A-Z][A-Z0-9_]*=' "$CASA_APP/.env.example" | cut -d= -f1)
  [ "${#faltam[@]}" -eq 0 ] || falha "variáveis de casa/.env.example ausentes em $ENV_FILE: ${faltam[*]}"
  for chave in "${OBRIGATORIAS[@]}"; do
    [ -n "$(valor_env "$chave")" ] || vazias+=("$chave")
  done
  [ "${#vazias[@]}" -eq 0 ] || falha "variáveis obrigatórias vazias em $ENV_FILE: ${vazias[*]}"
  local home_env v
  home_env="$(absoluto "$(valor_env CASA_HOME)")"
  [ "${home_env%/}" = "$HOME_DIR" ] || falha "CASA_HOME do .env ($home_env) não é a pasta do .env ($HOME_DIR)."
  v="$(valor_env ENDERECO_LAN)"
  [ -z "$v" ] || e_ip_local "$v" || falha "ENDERECO_LAN ($v) não é um IP da rede local (10.x, 172.x ou 192.x)."
}

com_lan() { [ -n "$(valor_env ENDERECO_LAN)" ]; }

dc() {
  local arquivos=(-f "$(caminho_docker "$CASA_APP/docker-compose.yml")")
  com_lan && arquivos+=(-f "$(caminho_docker "$CASA_APP/docker-compose.lan.yml")")
  docker compose --project-directory "$(caminho_docker "$CASA_APP")" "${arquivos[@]}" \
    --env-file "$(caminho_docker "$ENV_FILE")" "$@"
}

criar_pastas() {
  mkdir -p "$HOME_DIR/config/custom_components" || falha "não consegui criar $HOME_DIR/config/custom_components."
  chmod 700 "$HOME_DIR" 2>/dev/null || true
}

# Versão da Alexa Media Player instalada (vazio = nenhuma).
amp_instalada() {
  python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("version",""))' \
    "$HOME_DIR/config/custom_components/alexa_media/manifest.json" 2>/dev/null || true
}

# Baixa o zip da versão fixada, confere o hash e troca a pasta custom_components/alexa_media inteira.
instalar_amp() {
  local tmp destino="$HOME_DIR/config/custom_components"
  tmp="$(mktemp -d)" || falha "mktemp falhou."
  curl -fsSL --max-time 120 -o "$tmp/alexa_media.zip" "$AMP_URL" || { rm -rf "$tmp"; falha "não baixei $AMP_URL."; }
  [ "$(sha256_de "$tmp/alexa_media.zip")" = "$AMP_SHA256" ] \
    || { rm -rf "$tmp"; falha "hash do alexa_media.zip diferente do fixado (AMP_SHA256). Nada foi trocado."; }
  python3 -I -c '
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
for n in z.namelist():  # nada fora da pasta de destino
    if n.startswith("/") or ".." in n.split("/"):
        sys.exit(f"caminho suspeito no zip: {n}")
z.extractall(sys.argv[2])
' "$tmp/alexa_media.zip" "$tmp/alexa_media" || { rm -rf "$tmp"; falha "não extraí o alexa_media.zip."; }
  [ -f "$tmp/alexa_media/manifest.json" ] || { rm -rf "$tmp"; falha "o zip não tem manifest.json na raiz."; }
  # A versão antiga pode ter __pycache__ do root (o Home Assistant roda como root): apaga como root num container.
  if [ -e "$destino/alexa_media" ]; then
    docker run --rm --user 0 --entrypoint rm -v "$(caminho_docker "$destino"):/d" "$(imagem_postgres)" \
      -rf /d/alexa_media || { rm -rf "$tmp"; falha "não consegui apagar a versão antiga em $destino/alexa_media."; }
  fi
  [ ! -e "$destino/alexa_media" ] || { rm -rf "$tmp"; falha "$destino/alexa_media ainda existe; nada foi trocado."; }
  mv "$tmp/alexa_media" "$destino/alexa_media" \
    || { rm -rf "$tmp"; falha "não consegui pôr a integração em $destino (rode o preparar.sh de novo)."; }
  rm -rf "$tmp"
}

conferir_portas() {
  local id saida ruim=0 permitido
  id="$(dc ps -q homeassistant 2>/dev/null | tr -d '\r' | head -n 1)"
  [ -n "$id" ] || { echo "portas: homeassistant parado"; return 1; }
  permitido='^127\.0\.0\.1:'
  com_lan && permitido="^(127\\.0\\.0\\.1|$(valor_env ENDERECO_LAN | sed 's/\./\\./g')):"
  saida="$(docker port "$id" 8123/tcp 2>/dev/null | tr -d '\r' | tr '\n' ' ')"
  if [ -z "$saida" ] || printf '%s\n' $saida | grep -Evq "$permitido"; then
    echo "portas: 8123 em '${saida:-nenhuma}' (esperado só 127.0.0.1 e ENDERECO_LAN)"; ruim=1
  fi
  [ "$ruim" -eq 0 ] && echo "portas: ok (painel só no loopback$(com_lan && echo " e na rede de casa"))"
  return "$ruim"
}

# Primeiro usuário ainda não cadastrado no painel. .storage é do root (o Home Assistant roda como root): lê pelo
# container. Código 0 = cadastrado, 10 = falta cadastro; outro (container fora, JSON estranho) = falha, não "falta".
sem_cadastro() {
  local rc=0
  dc exec -T homeassistant python3 -c '
import json, sys
try:
    d = json.load(open("/config/.storage/onboarding"))["data"]["done"]
except FileNotFoundError:
    sys.exit(10)
sys.exit(0 if "user" in d else 10)' 2>/dev/null || rc=$?
  case "$rc" in
    0) return 1 ;;
    10) return 0 ;;
    *) falha "não consegui ler o cadastro no container (código $rc; docker compose logs homeassistant)." ;;
  esac
}
