#!/usr/bin/env bash
# Simula la historia completa que más vale la pena mostrar en la defensa:
# un deploy que sale mal y causa un incidente poco después.
#
# El truco: en vez de esperar 30 minutos reales para que la ventana de
# correlación tenga sentido, usamos timestamps EXPLÍCITOS. La API acepta
# 'deployed_at' y 'started_at' en el pasado — así el deploy "ocurrió" hace
# 12 minutos y el incidente "empezó" hace 8, sin que vos esperes nada.
#
# Uso:
#   ./deploy-then-incident.sh                  # servicio al azar
#   ./deploy-then-incident.sh svc_checkout      # servicio específico
#
# Variables: API_URL, WRITER_KEY

set -euo pipefail
cd "$(dirname "$0")"
source ./common.sh

require_api; require_jq

SVC="${1:-}"
if [[ -z "$SVC" ]]; then
  SVC=$(pick_service)
  [[ -z "$SVC" ]] && { fail "No hay servicios en el catálogo. Corré el seed primero."; exit 1; }
fi

VERSION="v$(( RANDOM % 9 + 1 )).$(( RANDOM % 20 )).$(( RANDOM % 9 ))"
SHA=$(printf "%08x%08x" $RANDOM $RANDOM)

# El deploy "ocurrió" hace 12 minutos.
DEPLOY_AT=$(offset_iso "-12 minutes")
# El incidente "empezó" hace 8 minutos — 4 minutos después del deploy,
# bien adentro de la ventana de correlación de 30 minutos.
INCIDENT_AT=$(offset_iso "-8 minutes")

heading "Escenario: deploy que causa un incidente — ${SVC}"
info "Usando timestamps explícitos para que la demo sea instantánea:"
info "  deploy:    ${DEPLOY_AT}  (hace 12 min)"
info "  incidente: ${INCIDENT_AT}  (hace 8 min, dentro de la ventana de 30 min)"

echo ""
step "Registrando el deploy..."
DEP_BODY=$(jq -n --arg svc "$SVC" --arg ver "$VERSION" --arg by "deploy-then-incident.sh" \
  --arg sha "$SHA" --arg at "$DEPLOY_AT" \
  '{service_id:$svc, version:$ver, status:"success", initiated_by:$by, commit_sha:$sha, deployed_at:$at}')
DEP=$(api_post "/api/v1/deployments" "$WRITER_KEY" "$DEP_BODY")
DEP_ID=$(echo "$DEP" | jq -r '.data.id')
ok "Deploy ${DEP_ID} — versión ${VERSION}"

echo ""
step "Registrando el incidente..."
INC_BODY=$(jq -n --arg svc "$SVC" --arg at "$INCIDENT_AT" \
  '{service_id:$svc, title:"Degradación tras deploy", severity:"sev2",
    source:"deploy-then-incident.sh", started_at:$at}')
INC=$(api_post "/api/v1/incidents" "$WRITER_KEY" "$INC_BODY")
INC_ID=$(echo "$INC" | jq -r '.data.id')
CORRELATED=$(echo "$INC" | jq -r '.data.related_deployment_id // empty')
ok "Incidente ${INC_ID}"

echo ""
if [[ "$CORRELATED" == "$DEP_ID" ]]; then
  ok "CORRELACIÓN AUTOMÁTICA CONFIRMADA: related_deployment_id = ${DEP_ID}"
else
  warn "No se encontró correlación automática (related_deployment_id: '${CORRELATED}')"
  info "Puede pasar si otro deploy más reciente del mismo servicio quedó más cerca."
fi

echo ""
step "Timeline resultante:"
TL=$(api_get "/api/v1/services/${SVC}/timeline?from=$(offset_iso "-1 hour")" "$READER_KEY")
echo "$TL" | jq -r '.data.events[] | "  \(.timestamp)  [\(.type)]  \(.summary)" + (if .correlated_with then "  ← correlacionado con " + .correlated_with else "" end)'

echo ""
info "Para mostrar esto en la demo: http://localhost:8000/demo → Explorar → ${SVC}"
info "El bloque ámbar del timeline va a mostrar la correlación con el caveat"
info "de que es una hipótesis, no una causalidad probada."
echo ""
info "id del incidente (por si querés resolverlo después): ${INC_ID}"
