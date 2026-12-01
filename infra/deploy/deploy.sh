#!/usr/bin/env bash
# Deploys one image to the EC2 host. Runs on the host, sent by the Deploy workflow via SSM Run Command,
# with the Compose files already written to $APP_DIR/compose.
#
#   deploy.sh <image-uri> <aws-region>      e.g. deploy.sh 1234.dkr.ecr.us-east-1.amazonaws.com/sentinelstream:<sha> us-east-1
#
# Steps: ECR login → secrets from Parameter Store → prune old images → compose pull/up → /healthz must
# report the new SHA → prune again, keeping only the new and the previous image.
# Every app container (api, scheduler, alert-worker, worker, research-worker) applies pending migrations at start (image entrypoint),
# and `up --wait` requires all of them to report healthy.
# If the new version fails its health check, the previously deployed image is started again.
set -euo pipefail

IMAGE="${1:?usage: deploy.sh <image-uri> <aws-region>}"
REGION="${2:?usage: deploy.sh <image-uri> <aws-region>}"

PROJECT="sentinelstream"
APP_DIR="/opt/${PROJECT}"
ENV_DIR="/run/${PROJECT}"   # tmpfs: secrets never touch the disk
REGISTRY="${IMAGE%%/*}"
TAG="${IMAGE##*:}"
DEPLOYED_FILE="${APP_DIR}/DEPLOYED"
DATA_DIR="/srv/${PROJECT}"   # EBS data volume (ADR 0001), mounted by the instance's user data
REQUIRED_SETTINGS=(POSTGRES_HOST POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD)

log() { echo "deploy: $*"; }

compose() {
  (cd "${APP_DIR}/compose" &&
    docker compose --project-name "${PROJECT}" -f docker-compose.yml -f docker-compose.prod.yml "$@")
}

load_secrets() {
  # Every parameter directly under /sentinelstream/ becomes NAME=value in the containers' env file.
  install -d -m 0700 "${ENV_DIR}"
  local tmp="${ENV_DIR}/app.env.tmp"
  (
    umask 077
    aws ssm get-parameters-by-path --region "${REGION}" --path "/${PROJECT}/" --recursive --with-decryption \
      --query 'Parameters[].[Name,Value]' --output text |
      awk -F'\t' -v prefix="/${PROJECT}/" '
        {
          name = substr($1, length(prefix) + 1)
          if (name ~ /^[A-Za-z_][A-Za-z0-9_]*$/) print name "=" substr($0, length($1) + 2)
        }' >"${tmp}"
  )
  mv "${tmp}" "${ENV_DIR}/app.env"
  log "loaded $(wc -l <"${ENV_DIR}/app.env") parameter(s) from /${PROJECT}/"

  local name missing=()
  for name in "${REQUIRED_SETTINGS[@]}"; do
    grep -q "^${name}=." "${ENV_DIR}/app.env" || missing+=("${name}")
  done
  if ((${#missing[@]})); then
    log "missing in Parameter Store under /${PROJECT}/: ${missing[*]} (see infra/terraform/README.md)"
    exit 1
  fi
}

check_data_volume() {
  # Without this, a missing mount would make Postgres initialise an empty cluster on the root disk.
  if ! mountpoint -q "${DATA_DIR}"; then
    log "data volume is not mounted at ${DATA_DIR}; refusing to start Postgres"
    exit 1
  fi
}

start() {
  local image="$1"
  export SENTINELSTREAM_IMAGE="${image}" AWS_REGION="${REGION}"
  compose pull --quiet
  compose up --detach --no-build --remove-orphans --wait --wait-timeout 120
}

prune_images() {
  # Keep only the app images named in "$@" (the new and the previous version) and those any container
  # uses; ECR keeps the last 30, so an older one can always be pulled again. The root disk is 12 GB and
  # each image ~300 MB: on 28 Nov 2026, 54 kept images (a week's deploys) filled it and a pull failed.
  local keep image
  docker images --format '{{.Repository}}:{{.Tag}}' "${REGISTRY}/${PROJECT}" | while read -r image; do
    for keep in "$@"; do
      [[ -n "${keep}" && "${image}" == *":${keep}" ]] && continue 2
    done
    docker rmi "${image}" >/dev/null 2>&1 || true   # still used by a container: kept
  done
  docker image prune --force >/dev/null   # dangling layers
  log "disk after pruning images: $(df -h --output=avail / | tail -1 | tr -d ' ') free"
}

healthy_version() {
  curl -fsS --max-time 5 http://127.0.0.1:8000/healthz |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["version"])'
}

log "deploying ${TAG}"
aws ecr get-login-password --region "${REGION}" |
  docker login --username AWS --password-stdin "${REGISTRY}" >/dev/null
load_secrets
check_data_volume

previous=""
[[ -f "${DEPLOYED_FILE}" ]] && previous="$(cat "${DEPLOYED_FILE}")"
prune_images "${TAG}" "${previous}"   # room for the pull

if start "${IMAGE}" && [[ "$(healthy_version || true)" == "${TAG}" ]]; then
  echo "${TAG}" >"${DEPLOYED_FILE}"
  prune_images "${TAG}" "${previous}"
  log "deployed ${TAG}"
  exit 0
fi

log "new version ${TAG} failed its health check"
compose ps || true
compose logs --tail 50 || true
if [[ -n "${previous}" && "${previous}" != "${TAG}" ]]; then
  log "rolling back to ${previous}"
  start "${REGISTRY}/${PROJECT}:${previous}" || log "rollback to ${previous} also failed"
fi
exit 1
