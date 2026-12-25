# Modelo do .env da câmera para os testes. Não roda sozinho: `source`.
# Usa cameras/.env.example; numa cópia sem os arquivos .env* (VM da fila), monta um só com o que os scripts pedem.
modelo_env_cameras() {  # <raiz do repositório>
  if [ -f "$1/cameras/.env.example" ]; then
    cat "$1/cameras/.env.example"
  else
    printf '%s\n' CAMERAS_HOME= COMPOSE_PROJECT_NAME=cameras CAMERA_IP= CAMERA_SENHA= LIMITE_GRAVACOES_GB=50 \
      DIAS_HD=15 PASTA_HD= ENDERECO_LAN= GPU_DRI=
  fi
}
