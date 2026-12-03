#!/usr/bin/env bash
# Confere o DNS da casa (PLANO 7b.2): container no ar, portas só onde podem e o DNS respondendo.
#
#   REDE_HOME=/srv/rede rede/scripts/conferir.sh
#
# Com --roteador, também mostra o DNS que o roteador entrega (dns-casa.py status). Fica fora do padrão: cada rodada
# faz login no roteador, e 3 senhas erradas bloqueiam o painel dele (o plano B).
# Saída diferente de zero = problema.
source "$(dirname "$0")/comum.sh"

roteador=0
case "${1:-}" in -h|--help) sed -n '2,8p' "$0"; exit 0 ;; --roteador) roteador=1 ;; "") ;; *) falha "opção desconhecida: $1" ;; esac

descobrir_home
conferir_env
ruim=0
conferir_portas || ruim=1
if sem_instalacao; then
  echo "dns: assistente de instalação do painel ainda não feito"; ruim=1
else
  if dns_ok 127.0.0.1 "$(valor_env PORTA_DNS_HOST)"; then echo "dns: ok no loopback"; else echo "dns: sem resposta no loopback"; ruim=1; fi
  if com_lan; then
    if dns_ok "$(valor_env ENDERECO_LAN)" 53; then echo "dns: ok na rede de casa"; else echo "dns: sem resposta na rede de casa"; ruim=1; fi
  fi
fi
if ! sem_instalacao && [ -n "$(valor_env ADGUARD_USUARIO)" ]; then
  python3 -I "$(dirname "$0")/configurar.py" --conferir --env "$ENV_FILE" | sed 's/^configurar: /ficha 19: /' || ruim=1
fi
if [ "$roteador" -eq 1 ]; then
  python3 -I "$(dirname "$0")/dns-casa.py" status --env "$ENV_FILE" | sed 's/^/roteador: /' || ruim=1
fi
[ "$ruim" -eq 0 ] && log "tudo certo." || log "problema (veja acima)."
exit "$ruim"
