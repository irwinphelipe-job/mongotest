#!/usr/bin/env bash
set -Eeuo pipefail

########################################
# Configurações
########################################

# "local" ou "aks"
AMBIENTE="${AMBIENTE:-local}"

# Namespace do AKS (usado no modo aks)
AKS_NAMESPACE="${AKS_NAMESPACE:-assis-core}"

# API
API_IMAGE="${API_IMAGE:-api-template}"   # será construído a partir de ./api
API_PORT_HOST="${API_PORT_HOST:-8085}"   # porta no host (container usa 8080)

# MongoDB (dev)
MONGO_ROOT_USER="${MONGO_ROOT_USER:-admin}"
MONGO_ROOT_PASS="${MONGO_ROOT_PASS:-secret}"
MONGO_DB="${MONGO_DB:-processos}"
MONGO_HOST_IN_DOCKER="mongodb"           # alias na rede docker
MONGO_URI="mongodb://${MONGO_ROOT_USER}:${MONGO_ROOT_PASS}@${MONGO_HOST_IN_DOCKER}:27017/${MONGO_DB}?authSource=admin"

# Nome da coleção (antes era 'clientes')
COLLECTION_NAME="${COLLECTION_NAME:-processos}"

# >>> Persistência (nomes dos volumes)
MONGO_VOLUME_NAME="${MONGO_VOLUME_NAME:-mongo-data}"
OPENSEARCH_VOLUME_NAME="${OPENSEARCH_VOLUME_NAME:-opensearch-data}"

# OpenSearch URL (depende do ambiente)
if [[ "$AMBIENTE" == "local" ]]; then
  OPENSEARCH_URL="https://admin:AssisCore2025@opensearch:9200"
else
  # Dashboards acessa o PF pelo host; no Linux garantimos o host-gateway
  OPENSEARCH_URL="https://admin:AssisCore2025@host.docker.internal:9201"
fi

# URL local (porta publicada) COM credenciais para o healthcheck
OPENSEARCH_URL_LOCAL="https://admin:AssisCore2025@localhost:9200"

########################################
# Funções auxiliares
########################################

mongo_exec() {
  docker exec mongodb mongosh \
    -u "${MONGO_ROOT_USER}" -p "${MONGO_ROOT_PASS}" --authenticationDatabase admin "$@"
}

wait_for_mongo() {
  echo "==> Aguardando MongoDB responder (com auth)..."
  for i in {1..30}; do
    if mongo_exec --quiet --eval "db.adminCommand({ ping: 1 })" >/dev/null 2>&1; then
      echo "Mongo pronto."
      return 0
    fi
    sleep 1
  done
  echo "ERRO: Mongo não respondeu a tempo."; exit 1
}

wait_for_port_https() {
  # $1 = url (https://user:pass@host:port)
  local url="$1"
  echo "==> Aguardando ${url}..."
  # Aumentado para ~3 min (60 * 3s)
  for i in {1..60}; do
    if curl --insecure -s "${url}" >/dev/null 2>&1; then
      echo "Disponível: ${url}"
      return 0
    fi
    sleep 3
  done
  echo "ERRO: ${url} não respondeu a tempo."; exit 1
}

########################################
# Rede/Volumes docker
########################################

echo "==> Criando rede Docker (private-net) se não existir..."
docker network inspect private-net >/dev/null 2>&1 || \
docker network create --subnet=172.21.0.0/16 private-net

echo "==> Criando volume do Mongo (persistência) se não existir..."
docker volume inspect "$MONGO_VOLUME_NAME" >/dev/null 2>&1 || docker volume create "$MONGO_VOLUME_NAME" >/dev/null

echo "==> Criando volume do OpenSearch (persistência) se não existir..."
docker volume inspect "$OPENSEARCH_VOLUME_NAME" >/dev/null 2>&1 || docker volume create "$OPENSEARCH_VOLUME_NAME" >/dev/null

########################################
# MongoDB
########################################

echo "==> Subindo MongoDB..."
docker rm -f mongodb >/dev/null 2>&1 || true
docker run -d \
  --name mongodb \
  --network private-net \
  --network-alias "${MONGO_HOST_IN_DOCKER}" \
  -e MONGO_INITDB_ROOT_USERNAME="${MONGO_ROOT_USER}" \
  -e MONGO_INITDB_ROOT_PASSWORD="${MONGO_ROOT_PASS}" \
  -p 27017:27017 \
  -v "${MONGO_VOLUME_NAME}:/data/db" \
  mongo:6

wait_for_mongo

echo "==> (Opcional) Seed idempotente no Mongo (${MONGO_DB}.${COLLECTION_NAME})..."
mongo_exec --quiet --eval "
  db = db.getSiblingDB('${MONGO_DB}');
  if (!db.getCollectionNames().includes('${COLLECTION_NAME}')) { db.createCollection('${COLLECTION_NAME}'); }
  if (!db.${COLLECTION_NAME}.findOne({seed:true})) { db.${COLLECTION_NAME}.insertOne({seed:true, criadoEm:new Date()}); }
"

########################################
# OpenSearch + Dashboards
########################################

if [[ "$AMBIENTE" == "local" ]]; then
  echo "==> Subindo OpenSearch local (9200)..."
  docker rm -f opensearch >/dev/null 2>&1 || true
  docker run -d \
    --name opensearch \
    --network private-net \
    -p 9200:9200 \
    -e "discovery.type=single-node" \
    -e "OPENSEARCH_INITIAL_ADMIN_PASSWORD=AssisCore2025" \
    -e "OPENSEARCH_JAVA_OPTS=-Xms1g -Xmx1g" \
    -v "${OPENSEARCH_VOLUME_NAME}:/usr/share/opensearch/data" \
    opensearchproject/opensearch:2.13.0 || {
      echo "Erro ao iniciar o OpenSearch. Logs:"
      docker logs opensearch
      exit 1
    }

  # Usa a URL COM credenciais e espera mais tempo
  wait_for_port_https "${OPENSEARCH_URL_LOCAL}"

  echo "==> Subindo OpenSearch Dashboards (5601) -> opensearch:9200..."
  docker rm -f opensearch-dashboards >/dev/null 2>&1 || true
  docker run -d \
    --name opensearch-dashboards \
    --network private-net \
    -p 5601:5601 \
    -e "OPENSEARCH_HOSTS=https://opensearch:9200" \
    -e "OPENSEARCH_USERNAME=admin" \
    -e "OPENSEARCH_PASSWORD=AssisCore2025" \
    -e "OPENSEARCH_SSL_VERIFICATIONMODE=none" \
    opensearchproject/opensearch-dashboards:2.13.0

elif [[ "$AMBIENTE" == "aks" ]]; then
  echo "==> Iniciando port-forward (AKS ${AKS_NAMESPACE} -> https://localhost:9201)..."
  kubectl -n "${AKS_NAMESPACE}" port-forward deployment/opensearch 9201:9200 >/dev/null 2>&1 &
  PF_PID=$!
  trap 'echo "Encerrando port-forward..."; kill -9 ${PF_PID} >/dev/null 2>&1 || true' EXIT

  for i in {1..30}; do
    if (command -v nc >/dev/null 2>&1 && nc -z localhost 9201) || curl -sk https://localhost:9201 >/dev/null 2>&1; then
      echo "Port-forward ativo."
      break
    fi
    sleep 1
  done

  echo "==> Subindo OpenSearch Dashboards (5601) -> host.docker.internal:9201..."
  docker rm -f opensearch-dashboards >/dev/null 2>&1 || true
  docker run -d \
    --name opensearch-dashboards \
    --network private-net \
    --add-host=host.docker.internal:host-gateway \
    -p 5601:5601 \
    -e "OPENSEARCH_HOSTS=https://host.docker.internal:9201" \
    -e "OPENSEARCH_USERNAME=admin" \
    -e "OPENSEARCH_PASSWORD=AssisCore2025" \
    -e "OPENSEARCH_SSL_VERIFICATIONMODE=none" \
    opensearchproject/opensearch-dashboards:2.13.0
else
  echo "Ambiente inválido: ${AMBIENTE}. Use 'local' ou 'aks'."; exit 1
fi

########################################
# Infos finais
########################################

# curl -X POST "http://localhost:${API_PORT_HOST}/processos" \
#   -H "Content-Type: application/json" \
#   -d '{"numero":"0001234-56.2025.8.19.0001","classe":"XYZ"}'

# Conexão com o mongo
# mongodb://admin:secret@localhost:27017/processos?authSource=admin
