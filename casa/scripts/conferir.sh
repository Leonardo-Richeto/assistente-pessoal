#!/usr/bin/env bash
# Confere a casa (PLANO 12.3): container no ar, painel só onde pode, a versão fixada da Alexa Media Player e a API
# respondendo.
#
#   CASA_HOME=/srv/casa casa/scripts/conferir.sh
#
# Saída diferente de zero = problema.
source "$(dirname "$0")/comum.sh"

case "${1:-}" in -h|--help) sed -n '2,7p' "$0"; exit 0 ;; "") ;; *) falha "opção desconhecida: $1" ;; esac

descobrir_home
conferir_env
ruim=0
conferir_portas || ruim=1
v="$(amp_instalada)"
if [ "$v" = "$AMP_VERSAO" ]; then echo "alexa media player: $v"; else echo "alexa media player: '${v:-nenhuma}' (esperado $AMP_VERSAO)"; ruim=1; fi
codigo="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://127.0.0.1:$(valor_env PORTA_PAINEL_HOST)/api/" || true)"
# 401 = a API está de pé e pede token (o certo sem token).
if [ "$codigo" = 401 ]; then echo "api: ok (pede token)"; else echo "api: HTTP ${codigo:-sem resposta} (esperado 401)"; ruim=1; fi
if sem_cadastro; then echo "cadastro: falta o primeiro usuário no painel"; ruim=1; else echo "cadastro: feito"; fi
[ "$ruim" -eq 0 ] && log "tudo certo." || log "problema (veja acima)."
exit "$ruim"
