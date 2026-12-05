#!/usr/bin/env bash
# Sobe o Home Assistant da casa (PLANO 12.3, Ficha 21) com a Alexa Media Player e confere. Idempotente: rode de novo
# depois de mudar a versão.
#
#   CASA_HOME=/srv/casa casa/scripts/preparar.sh
#
# Primeira vez: o painel pede o cadastro do usuário. Siga o roteiro de docs/IMPLANTACAO.md ("Casa (12.3)").
source "$(dirname "$0")/comum.sh"

case "${1:-}" in -h|--help) sed -n '2,7p' "$0"; exit 0 ;; "") ;; *) falha "opção desconhecida: $1" ;; esac

descobrir_home
conferir_env
criar_pastas
reiniciar=0
if [ "$(amp_instalada)" != "$AMP_VERSAO" ]; then
  log "instalando a Alexa Media Player $AMP_VERSAO (era: $(amp_instalada || true))"
  instalar_amp
  reiniciar=1
fi
log "subindo o Home Assistant"
dc_quieto up -d homeassistant || falha "docker compose up falhou."
# Integração trocada com o Home Assistant já de pé: só vale depois de reiniciar.
[ "$reiniciar" -eq 0 ] || dc_quieto restart homeassistant || falha "não consegui reiniciar o Home Assistant."
esperar_saudavel homeassistant 300 || falha "o Home Assistant não subiu (docker compose logs homeassistant)."

if sem_cadastro; then
  log "primeira subida: falta cadastrar o usuário no painel."
  if com_lan; then
    log "abra http://$(valor_env ENDERECO_LAN):$(valor_env PORTA_PAINEL_LAN) num aparelho da rede de casa."
  else
    log "abra http://127.0.0.1:$(valor_env PORTA_PAINEL_HOST)."
  fi
  log "depois siga o roteiro (Alexa Media Player e token) e rode este script de novo para conferir."
  exit 0
fi
bash "$(dirname "$0")/conferir.sh" || falha "a conferência achou problema (veja acima)."
