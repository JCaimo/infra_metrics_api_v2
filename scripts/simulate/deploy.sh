#!/usr/bin/env bash
# Simula un deployment.
#
# Uso:
#   ./deploy.sh                          # deploy exitoso a un servicio al azar
#   ./deploy.sh svc_checkout              # deploy exitoso al servicio indicado
#   ./deploy.sh svc_checkout failed        # deploy que falla
#   ./deploy.sh svc_checkout --idempotent  # muestra la idempotencia: manda el
#                                           # mismo commit dos veces y compara
#
# Variables: API_URL, WRITER_KEY (ver common.sh)

set -euo pipefail
cd "$(dirname "$0")"
source ./common.sh

require_api; require_jq

SVC="${1:-}"
MODE="${2:-success}"

if [[ -z "$SVC" || "$SVC" == "--idempotent" ]]; then
  [[ "$SVC" == "--idempotent" ]] && MODE="--idempotent"
  SVC=$(pick_service)
  [[ -z "$SVC" ]] && { fail "No hay servicios en el catálogo. Corré el seed primero."; exit 1; }
fi

VERSION="v$(( RANDOM % 9 + 1 )).$(( RANDOM % 20 )).$(( RANDOM % 9 ))"
SHA=$(printf "%08x%08x" $RANDOM $RANDOM)
NOW=$(now_iso)

heading "Simulando deployment"
step "Servicio: ${SVC}"
step "Versión:  ${VERSION}"
step "Commit:   ${SHA}"

BODY=$(jq -n \
  --arg svc "$SVC" --arg ver "$VERSION" --arg status "$MODE" \
  --arg by "simulate-deploy.sh" --arg sha "$SHA" --arg at "$NOW" \
  '{service_id:$svc, version:$ver, status:(if $status=="--idempotent" then "success" else $status end),
    initiated_by:$by, commit_sha:$sha, deployed_at:$at}')

if [[ "$MODE" == "--idempotent" ]]; then
  heading "Demostrando idempotencia"
  IDEM_KEY="demo-$(date +%s)"

  step "Primer intento (Idempotency-Key: ${IDEM_KEY})"
  R1=$(curl -s -w "\n%{http_code}" -X POST "${API}/api/v1/deployments" \
    -H "X-API-Key: ${WRITER_KEY}" -H "Content-Type: application/json" \
    -H "Idempotency-Key: ${IDEM_KEY}" -d "$BODY")
  S1=$(echo "$R1" | tail -n1); B1=$(echo "$R1" | sed '$d')
  ID1=$(echo "$B1" | jq -r '.data.id')
  [[ "$S1" == "201" ]] && ok "201 Created — id ${ID1}" || fail "esperaba 201, vino ${S1}"

  step "Segundo intento — MISMO Idempotency-Key y mismo body"
  R2=$(curl -s -w "\n%{http_code}" -X POST "${API}/api/v1/deployments" \
    -H "X-API-Key: ${WRITER_KEY}" -H "Content-Type: application/json" \
    -H "Idempotency-Key: ${IDEM_KEY}" -d "$BODY")
  S2=$(echo "$R2" | tail -n1); B2=$(echo "$R2" | sed '$d')
  ID2=$(echo "$B2" | jq -r '.data.id')
  REPLAY=$(echo "$R2" | grep -io "x-idempotent-replay: true" || true)

  if [[ "$S2" == "200" && "$ID1" == "$ID2" ]]; then
    ok "200 OK — mismo id (${ID2}), NO se duplicó"
  else
    fail "esperaba 200 con el mismo id; vino ${S2} / id ${ID2}"
  fi

  echo ""
  info "Esto es lo que evita que un pipeline que reintenta por un timeout"
  info "de red termine creando dos deployments para el mismo commit."
  exit 0
fi

RESULT=$(api_post "/api/v1/deployments" "$WRITER_KEY" "$BODY")
ID=$(echo "$RESULT" | jq -r '.data.id')

if [[ "$MODE" == "failed" ]]; then
  warn "Deployment registrado con status FAILED — id ${ID}"
  info "Esto no dispara nada automático: el registro es solo informativo."
  info "El circuit breaker real vive en ECS/CodeDeploy, no en este endpoint."
else
  ok "Deployment registrado — id ${ID}"
fi

echo ""
info "Verlo en la demo: http://localhost:8000/demo → pestaña Deployments"
info "Verlo por API:    curl -H 'X-API-Key: ${READER_KEY}' '${API}/api/v1/deployments?service_id=${SVC}' | jq"
