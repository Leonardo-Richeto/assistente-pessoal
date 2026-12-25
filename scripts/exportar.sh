#!/usr/bin/env bash
# Gera o pacote de backup/migração: um único arquivo assistente-AAAAMMDD-HHMM.tar.age, cifrado
# com a chave PÚBLICA do age (AGE_DESTINATARIO no .env). Mesmo script para o backup diário e
# para a migração (docs/MIGRACAO.md).
#
#   scripts/exportar.sh                    # pacote em BACKUP_DESTINO (ou <home>/backups)
#   scripts/exportar.sh --destino <pasta>  # outra pasta (ex.: HD externo)
#   scripts/exportar.sh --congelar         # migração: deixa tudo parado, menos o Postgres
#   scripts/exportar.sh --retencao         # backup diário: mantém 7 diários e 4 semanais
#
# No backup diário, nada para: o pg_dump tira uma foto consistente com o servidor ligado. Só
# --congelar (migração) para os serviços que gravam (servidor, Tailscale e o que vier). Gera:
#   banco.dump      pg_dump -Fc (tabelas, dados, índices, sequences, GRANTs, alembic_version)
#   contagens.tsv   linhas por tabela do próprio dump (restaurado num banco temporário), para o importar conferir
#   vault.tar       <home>/vault inteiro, com o .git
#   sessoes.tar     <home>/data/sessoes (login OAuth e, no futuro, outras sessões)
#   tailscale.tar   <home>/data/tailscale (identidade do nó; o importar só usa se pedirem)
#   env             o .env
#   config.tar      compose.*.yml e *.env ao lado do .env (fila de desenvolvimento e avisos), se houver
#   segredos.env    SEGREDOS_ARQUIVO, se preenchido (Ficha 20; o importar não restaura: copie à mão)
#   casa.tar        CASA_CONFIG, se preenchido: configuração do Home Assistant, com o login da Amazon (Ficha 21), sem
#                   histórico, logs e backups dele; o importar não restaura: extraia à mão em ${CASA_HOME}/config
#   manifesto.json  commit, versão do schema, data, máquina, arquivos e contagens
#   SHA256SUMS      hash de cada arquivo acima
# Nunca copia data/postgres. Sem a chave privada, nada do pacote é legível.
# Com --congelar, os serviços ficam parados no fim; se der erro, voltam ao estado anterior.
source "$(dirname "$0")/lib.sh"

DESTINO=""
CONGELAR=0
RETENCAO=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --destino) DESTINO="${2:-}"; shift 2 || falha "--destino precisa de uma pasta." ;;
    --congelar) CONGELAR=1; shift ;;
    --retencao) RETENCAO=1; shift ;;
    -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
    *) falha "opção desconhecida: $1 (veja --help)" ;;
  esac
done

descobrir_home
# Só o backup diário conta: pacote avulso ou de migração não registra resultado.
INSTANCIA="$(valor_env COMPOSE_PROJECT_NAME)"
[ "$RETENCAO" -eq 0 ] || iniciar_resultado "${INSTANCIA:-assistente}" "${DESTINO:-$(valor_env BACKUP_DESTINO)}"
conferir_env

DESTINATARIO="$(valor_env AGE_DESTINATARIO)"
case "$DESTINATARIO" in
  age1*) ;;
  *) falha "AGE_DESTINATARIO vazio ou inválido no .env (precisa ser a chave pública age1...)." ;;
esac
if servico_definido paperless; then
  falha "o compose do assistente tem um serviço paperless: o Paperless é projeto próprio (paperless/, Ficha 6), com backup em paperless/scripts/exportar.sh."
fi

[ -n "$DESTINO" ] || DESTINO="$(valor_env BACKUP_DESTINO)"
[ -n "$DESTINO" ] || DESTINO="$HOME_DIR/backups"
DESTINO="$(absoluto "$DESTINO")"
umask 077
mkdir -p "$DESTINO" "$HOME_DIR/backups" || falha "não consegui criar $DESTINO."
conferir_instancia_da_pasta "$DESTINO" "$(valor_env COMPOSE_PROJECT_NAME)" "$RETENCAO"

# Texto aberto só aqui, no mesmo disco dos dados, e apagado no fim (sucesso ou erro).
TMP="$HOME_DIR/backups/.tmp-exportar-$$"
PARADOS=()
limpar() {
  local codigo=$?
  rm -rf "$TMP"
  rm -f "${PARCIAL:-}"
  apagar_banco_conferencia
  if [ "${#PARADOS[@]}" -gt 0 ]; then
    if [ "$CONGELAR" -eq 1 ] && [ "$codigo" -eq 0 ]; then
      log "congelado: ficam parados ${PARADOS[*]}. Nada mais é gravado nesta máquina."
    else
      log "religando: ${PARADOS[*]}"
      dc_quieto up -d --no-build "${PARADOS[@]}" || aviso "não consegui religar ${PARADOS[*]}; rode: docker compose up -d"
    fi
  fi
  registrar_resultado "$codigo"
  exit "$codigo"
}
trap limpar EXIT
trap 'exit 130' INT TERM
mkdir -p "$TMP" || falha "não consegui criar $TMP."

# --- 1. Postgres de pé; o resto parado só na migração ------------------------------------------
dc_quieto up -d --no-build postgres || falha "não consegui subir o Postgres (docker compose up -d postgres)."
esperar_saudavel postgres || falha "o Postgres não está saudável."

if [ "$CONGELAR" -eq 1 ]; then
  while IFS= read -r s; do
    [ -n "$s" ] && [ "$s" != postgres ] && PARADOS+=("$s")
  done < <(dc ps --status running --services 2>/dev/null | tr -d '\r')
  if [ "${#PARADOS[@]}" -gt 0 ]; then
    log "parando quem grava: ${PARADOS[*]}"
    dc_quieto stop "${PARADOS[@]}" || falha "não consegui parar ${PARADOS[*]}."
  fi
fi

# --- 2. Banco ------------------------------------------------------------------------------------
log "pg_dump"
dc exec -T postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' >"$TMP/banco.dump" \
  || falha "pg_dump falhou."
[ -s "$TMP/banco.dump" ] || falha "o dump saiu vazio."
ITENS="$(dc exec -T postgres pg_restore --list <"$TMP/banco.dump" 2>/dev/null | grep -c ' TABLE DATA ')"
[ "${ITENS:-0}" -ge 1 ] || falha "pg_restore --list não achou dados de tabela no dump."
contagens_do_dump "$TMP/banco.dump" "$TMP/contagens.tsv" || falha "não consegui contar as linhas do dump."
[ -s "$TMP/contagens.tsv" ] || falha "contagem vazia: o banco não tem tabelas?"
SCHEMA="$SCHEMA_DO_DUMP"
[ -n "$SCHEMA" ] || falha "sem alembic_version no banco: a migração nunca rodou?"

# --- 3. Arquivos --------------------------------------------------------------------------------
if ! pasta_vazia "$HOME_DIR/vault"; then
  log "vault"
  # Com o servidor e o Syncthing ligados, arquivo mudado durante a leitura dá código 1 no GNU tar: não é falha.
  rc=0; tar -C "$HOME_DIR" -cf "$TMP/vault.tar" vault || rc=$?
  [ "$rc" -le 1 ] || falha "tar do vault falhou."
  [ "$rc" -eq 0 ] || aviso "o vault mudou durante a cópia (normal com o servidor ligado)."
fi
for sub in sessoes tailscale; do
  if ! pasta_vazia "$HOME_DIR/data/$sub"; then
    log "data/$sub"
    tar_data_criar "$sub" >"$TMP/$sub.tar" || falha "tar de data/$sub falhou."
  fi
done
cp "$ENV_FILE" "$TMP/env" || falha "não consegui copiar o .env."
empacotar_config "$HOME_DIR" "$TMP/config.tar" || falha "não consegui copiar a configuração ao lado do .env."
SEGREDOS="$(valor_env SEGREDOS_ARQUIVO)"
if [ -n "$SEGREDOS" ]; then  # Ficha 20: cópia oficial dos segredos de máquina (só na instância do Leonardo)
  cp "$SEGREDOS" "$TMP/segredos.env" || falha "não consegui copiar $SEGREDOS (SEGREDOS_ARQUIVO)."
fi
CASA="$(valor_env CASA_CONFIG)"
if [ -n "$CASA" ]; then  # Ficha 21, regra 7: o cookie da Amazon fica só aqui e no backup cifrado
  log "casa (Home Assistant)"
  [ -d "$CASA" ] || falha "CASA_CONFIG ($CASA) não é uma pasta."
  # .storage é do root (o Home Assistant roda como root): lê como root num container, como o tar_data_criar.
  rc=0
  docker run --rm --user 0 --entrypoint tar -v "$(caminho_docker "$CASA"):/c:ro" "$(imagem_postgres)" \
    -C /c --numeric-owner --warning=no-file-changed --warning=no-file-removed --ignore-failed-read \
    --exclude=./backups --exclude=./tts --exclude=./deps --exclude='./home-assistant_v2.db*' \
    --exclude='./home-assistant.log*' -cf - . >"$TMP/casa.tar" || rc=$?
  [ "$rc" -le 1 ] || falha "tar da casa falhou."
  [ "$rc" -eq 0 ] || aviso "a configuração da casa mudou durante a cópia (normal com o Home Assistant ligado)."
fi

# --- 4. Manifesto e hashes -------------------------------------------------------------------
COMMIT="$(git -C "$(caminho_docker "$APP")" rev-parse HEAD 2>/dev/null || echo desconhecido)"
[ -z "$(git -C "$(caminho_docker "$APP")" status --porcelain 2>/dev/null)" ] || COMMIT="$COMMIT+alterado"
CARIMBO="$(date +%Y%m%d-%H%M)"
NOME="assistente-$CARIMBO.tar.age"
[ ! -e "$DESTINO/$NOME" ] || { CARIMBO="$(date +%Y%m%d-%H%M%S)"; NOME="assistente-$CARIMBO.tar.age"; }

json() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }
{
  printf '{\n  "formato": 1,\n'
  printf '  "criado_em": "%s",\n' "$(date +%Y-%m-%dT%H:%M:%S%z)"
  printf '  "maquina": "%s",\n' "$(json "$(hostname 2>/dev/null || echo desconhecida)")"
  printf '  "commit": "%s",\n' "$(json "$COMMIT")"
  printf '  "schema": "%s",\n' "$(json "$SCHEMA")"
  printf '  "arquivos": {'
  sep=""
  for f in "$TMP"/*; do
    [ "$(basename "$f")" = manifesto.json ] && continue  # o próprio arquivo, ainda sendo escrito
    printf '%s\n    "%s": {"bytes": %s, "sha256": "%s"}' "$sep" "$(basename "$f")" "$(wc -c <"$f" | tr -d ' ')" "$(sha256_de "$f")"
    sep=","
  done
  printf '\n  },\n  "contagens": {'
  sep=""
  while IFS="$(printf '\t')" read -r t n; do
    printf '%s\n    "%s": %s' "$sep" "$(json "$t")" "$n"
    sep=","
  done <"$TMP/contagens.tsv"
  printf '\n  }\n}\n'
} >"$TMP/manifesto.json"
SOMAS="$(cd "$TMP" && for f in *; do printf '%s  %s\n' "$(sha256_de "$f")" "$f"; done)" \
  || falha "não consegui calcular os hashes."
printf '%s\n' "$SOMAS" >"$TMP/SHA256SUMS" || falha "não consegui gravar SHA256SUMS."

# --- 5. Pacote cifrado ---------------------------------------------------------------------------
PARCIAL="$DESTINO/$NOME.parcial"
log "cifrando para $DESTINO/$NOME"
tar -C "$TMP" -cf - . | cifrar "$DESTINATARIO" >"$PARCIAL" || falha "tar ou age falhou."
[ -s "$PARCIAL" ] || falha "o pacote saiu vazio."
mv "$PARCIAL" "$DESTINO/$NOME" || falha "não consegui renomear o pacote."
RESULTADO_BYTES="$(wc -c <"$DESTINO/$NOME" | tr -d ' ')"
PARCIAL=""
printf '%s  %s\n' "$(sha256_de "$DESTINO/$NOME")" "$NOME" >"$DESTINO/$NOME.sha256"
log "feito: $DESTINO/$NOME ($(wc -c <"$DESTINO/$NOME" | tr -d ' ') bytes; schema $SCHEMA; commit ${COMMIT:0:12})"

# --- 6. Retenção ---------------------------------------------------------------------------------
if [ "$RETENCAO" -eq 1 ]; then
  while IFS= read -r velho; do
    [ -n "$velho" ] || continue
    rm -f -- "$DESTINO/$velho" "$DESTINO/$velho.sha256" && log "apagado pela retenção (7 diários, 4 semanais): $velho"
  done < <(pacotes_a_apagar "$DESTINO" 7 4)
fi
exit 0
