#!/usr/bin/env bash
# Sobe o AdGuard Home (DNS da casa, PLANO 7b.2) e confere. Idempotente: rode de novo depois de mudar a versão.
#
#   REDE_HOME=/srv/rede rede/scripts/preparar.sh
#
# Primeira vez: o AdGuard abre o assistente de instalação no painel (túnel SSH para a PORTA_PAINEL_HOST). Siga o
# roteiro de docs/IMPLANTACAO.md ("Rede (7b.2)") e rode este script de novo para conferir.
# Não mexe no roteador: quem troca o DNS da casa é o rede/scripts/dns-casa.py, à mão.
source "$(dirname "$0")/comum.sh"

case "${1:-}" in -h|--help) sed -n '2,8p' "$0"; exit 0 ;; "") ;; *) falha "opção desconhecida: $1" ;; esac

descobrir_home
conferir_env
criar_pastas
log "subindo o AdGuard Home"
dc_quieto up -d adguard || falha "docker compose up falhou."
esperar_saudavel adguard 120 || falha "o AdGuard não subiu (docker compose logs adguard)."

if sem_instalacao; then
  log "primeira subida: falta o assistente de instalação no painel."
  log "no Mac: ssh -L 18060:127.0.0.1:$(valor_env PORTA_PAINEL_HOST) <i7> e abra http://127.0.0.1:18060"
  log "painel: todas as interfaces, porta 3000; DNS: todas as interfaces, porta 53. Depois rode este script de novo."
  exit 0
fi
if [ -n "$(valor_env ADGUARD_USUARIO)" ] && [ -n "$(valor_env ADGUARD_SENHA)" ]; then
  python3 -I "$(dirname "$0")/configurar.py" --env "$ENV_FILE" || falha "o configurar.py falhou (veja acima)."
else
  aviso "sem ADGUARD_USUARIO e ADGUARD_SENHA no .env: a Ficha 19 não foi aplicada (listas, proteção, 7 dias)."
fi
bash "$(dirname "$0")/conferir.sh" || falha "a conferência achou problema (veja acima)."
log "pronto.$(com_lan && echo " DNS em $(valor_env ENDERECO_LAN):53; painel em http://$(valor_env ENDERECO_LAN):$(valor_env PORTA_PAINEL_LAN)")"
log "o roteador ainda entrega o DNS de sempre. Para trocar: python3 -I rede/scripts/dns-casa.py adguard"
