#!/usr/bin/env bash
# Funções comuns dos scripts do DNS da casa (PLANO 7b.2). Não roda sozinho: `source "$(dirname "$0")/comum.sh"`.
# Reaproveita scripts/lib.sh do assistente (log, esperar_saudavel, valor_env) e troca o `dc` pelo compose de rede/.
#
# Onde fica o estado: REDE_HOME (variável de ambiente, obrigatória). Nunca adivinha.

source "$(dirname "${BASH_SOURCE[0]}")/../../scripts/lib.sh"

REDE_APP="$APP/rede"

descobrir_home() {
  [ -n "${REDE_HOME:-}" ] || falha "defina REDE_HOME=<pasta do estado do DNS> (ex.: /srv/rede)."
  HOME_DIR="$(absoluto "$REDE_HOME")"
  HOME_DIR="${HOME_DIR%/}"
  ENV_FILE="$HOME_DIR/.env"
}

OBRIGATORIAS=(REDE_HOME COMPOSE_PROJECT_NAME PORTA_PAINEL_HOST PORTA_DNS_HOST)

e_ip_local() { [[ "$1" =~ ^(10|172|192)\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; }

conferir_env() {
  [ -f "$ENV_FILE" ] || falha "sem $ENV_FILE. Copie rede/.env.example para lá e preencha."
  local faltam=() vazias=() chave
  while IFS= read -r chave; do
    tem_chave_env "$chave" || faltam+=("$chave")
  done < <(grep -E '^[A-Z][A-Z0-9_]*=' "$REDE_APP/.env.example" | cut -d= -f1)
  [ "${#faltam[@]}" -eq 0 ] || falha "variáveis de rede/.env.example ausentes em $ENV_FILE: ${faltam[*]}"
  for chave in "${OBRIGATORIAS[@]}"; do
    [ -n "$(valor_env "$chave")" ] || vazias+=("$chave")
  done
  [ "${#vazias[@]}" -eq 0 ] || falha "variáveis obrigatórias vazias em $ENV_FILE: ${vazias[*]}"
  local home_env
  home_env="$(absoluto "$(valor_env REDE_HOME)")"
  [ "${home_env%/}" = "$HOME_DIR" ] || falha "REDE_HOME do .env ($home_env) não é a pasta do .env ($HOME_DIR)."
  local v
  for chave in ENDERECO_LAN ROTEADOR_IP DNS_ADGUARD; do
    v="$(valor_env "$chave")"
    [ -z "$v" ] || e_ip_local "$v" || falha "$chave ($v) não é um IP da rede local (10.x, 172.x ou 192.x)."
  done
}

dc() {
  local arquivos=(-f "$(caminho_docker "$REDE_APP/docker-compose.yml")")
  com_lan && arquivos+=(-f "$(caminho_docker "$REDE_APP/docker-compose.lan.yml")")
  docker compose --project-directory "$(caminho_docker "$REDE_APP")" "${arquivos[@]}" \
    --env-file "$(caminho_docker "$ENV_FILE")" "$@"
}

com_lan() { [ -n "$(valor_env ENDERECO_LAN)" ]; }

criar_pastas() {
  local d
  for d in conf trabalho; do
    mkdir -p "$HOME_DIR/$d" || falha "não consegui criar $HOME_DIR/$d."
  done
  chmod 700 "$HOME_DIR" 2>/dev/null || true
}

# O assistente de instalação da tela ainda não rodou (sem AdGuardHome.yaml): o DNS só responde depois dele.
sem_instalacao() { [ ! -s "$HOME_DIR/conf/AdGuardHome.yaml" ]; }

# Resposta a uma consulta DNS (python3 do host, sem dig). Uso: dns_ok <ip> <porta>
dns_ok() {
  python3 -I -c '
import random, socket, struct, sys
ip, porta = sys.argv[1], int(sys.argv[2])
i = random.randint(0, 65535)
q = struct.pack(">HHHHHH", i, 0x0100, 1, 0, 0, 0) + b"\x07example\x03com\x00" + struct.pack(">HH", 1, 1)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(3)
try:
    s.sendto(q, (ip, porta)); r, _ = s.recvfrom(512)
except OSError:
    sys.exit(1)
rid, flags = struct.unpack(">HH", r[:4])
sys.exit(0 if rid == i and flags & 0x8000 and flags & 0xF == 0 else 1)
' "$1" "$2"
}

conferir_portas() {
  local id saida ruim=0 permitido p
  id="$(dc ps -q adguard 2>/dev/null | tr -d '\r' | head -n 1)"
  [ -n "$id" ] || { echo "portas: adguard parado"; return 1; }
  permitido='^127\.0\.0\.1:'
  com_lan && permitido="^(127\\.0\\.0\\.1|$(valor_env ENDERECO_LAN | sed 's/\./\\./g')):"
  for p in 53/udp 53/tcp 3000/tcp; do
    saida="$(docker port "$id" "$p" 2>/dev/null | tr -d '\r' | tr '\n' ' ')"
    if [ -z "$saida" ] || printf '%s\n' $saida | grep -Evq "$permitido"; then
      echo "portas: $p em '${saida:-nenhuma}' (esperado só 127.0.0.1 e ENDERECO_LAN)"; ruim=1
    fi
  done
  for p in 80/tcp 443/tcp 853/tcp 67/udp 68/udp; do
    [ -z "$(docker port "$id" "$p" 2>/dev/null)" ] || { echo "portas: $p publicada (não pode)"; ruim=1; }
  done
  [ "$ruim" -eq 0 ] && echo "portas: ok (53 e painel só no loopback$(com_lan && echo " e na rede de casa"))"
  return "$ruim"
}
