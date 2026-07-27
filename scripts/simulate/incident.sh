#!/usr/bin/env bash
# Simula el ciclo de vida completo de un incidente: abrir, mitigar, resolver.
#
# Uso:
#   ./incident.sh                       # SEV1 en un servicio al azar, ciclo completo
#   ./incident.sh svc_search sev2        # severidad específica
#   ./incident.sh svc_search sev1 open   # lo deja ABIERTO (no lo resuelve)
#
# Entre cada paso hace una pausa corta (real, breve) para que se note el
# cambio si estás mirando la demo en paralelo. No son esperas de 30 minutos:
# son 2 segundos, solo para que la secuencia se pueda seguir con los ojos.
#
# Variables: API_URL, WRITER_KEY, PAUSE (segundos entre pasos, default 2)

set -euo pipefail
cd "$(dirname "$0")"
source ./common.sh

require_api; require_jq

SVC="${1:-}"
SEV="${2:-sev1}"
STOP_AT="${3:-resolved}"   # open | mitigated | resolved
PAUSE="${PAUSE:-2}"

if [[ -z "$SVC" ]]; then
  SVC=$(pick_service)
  [[ -z "$SVC" ]] && { fail "No hay servicios en el catálogo. Corré el seed primero."; exit 1; }
fi

TITLES=("Latencia elevada en el endpoint principal" "Tasa de errores 5xx por encima del umbral" \
        "Timeout contra una dependencia upstream" "Pool de conexiones agotado")
TITLE="${TITLES[$((RANDOM % ${#TITLES[@]}))]}"

heading "Simulando incidente — ${SEV} en ${SVC}"

step "Estado ANTES:"
BEFORE=$(api_get "/api/v1/services/${SVC}" "$READER_KEY")
echo "$BEFORE" | jq -r '.data | "  current_status: \(.current_status)"'

echo ""
step "Abriendo incidente: \"${TITLE}\""
BODY=$(jq -n --arg svc "$SVC" --arg t "$TITLE" --arg sev "$SEV" \
  '{service_id:$svc, title:$t, severity:$sev, source:"simulate-incident.sh"}')
OPENED=$(api_post "/api/v1/incidents" "$WRITER_KEY" "$BODY")
INC_ID=$(echo "$OPENED" | jq -r '.data.id')
CORRELATED=$(echo "$OPENED" | jq -r '.data.related_deployment_id // empty')
ok "Incidente ${INC_ID} abierto"
[[ -n "$CORRELATED" ]] && info "Correlacionado automáticamente con el deploy ${CORRELATED}"

sleep "$PAUSE"
step "Estado DURANTE (con el incidente abierto):"
DURING=$(api_get "/api/v1/services/${SVC}" "$READER_KEY")
echo "$DURING" | jq -r '.data | "  current_status: \(.current_status)"'

if [[ "$STOP_AT" == "open" ]]; then
  echo ""
  warn "Dejado ABIERTO a propósito (tercer argumento = open)."
  info "id del incidente: ${INC_ID}"
  info "Para resolverlo después: curl -X PATCH -H 'X-API-Key: ${WRITER_KEY}' \\"
  info "  -H 'Content-Type: application/json' -d '{\"status\":\"resolved\"}' \\"
  info "  ${API}/api/v1/incidents/${INC_ID}"
  exit 0
fi

sleep "$PAUSE"
echo ""
step "Mitigando..."
api_patch "/api/v1/incidents/${INC_ID}" "$WRITER_KEY" '{"status":"mitigated"}' >/dev/null
ok "Incidente mitigado"
info "Nota: el downtime sigue contando a toda severidad hasta que se RESUELVE,"
info "no hasta que se mitiga — mitigado no es lo mismo que resuelto."

if [[ "$STOP_AT" == "mitigated" ]]; then
  echo ""
  warn "Dejado en MITIGATED a propósito."
  info "id del incidente: ${INC_ID}"
  exit 0
fi

sleep "$PAUSE"
echo ""
step "Resolviendo..."
RESOLVED=$(api_patch "/api/v1/incidents/${INC_ID}" "$WRITER_KEY" '{"status":"resolved"}')
DURATION=$(echo "$RESOLVED" | jq -r '.data.duration_seconds')
ok "Incidente resuelto — duración calculada por la API: ${DURATION}s"

sleep 1
step "Estado DESPUÉS:"
AFTER=$(api_get "/api/v1/services/${SVC}" "$READER_KEY")
echo "$AFTER" | jq -r '.data | "  current_status: \(.current_status)"'

echo ""
if [[ "$SEV" == "sev1" || "$SEV" == "sev2" ]]; then
  info "Como es ${SEV}, este incidente SÍ descontó disponibilidad del día de hoy."
else
  info "Como es ${SEV}, este incidente NO descuenta disponibilidad (regla de negocio)."
fi
info "Verlo en la demo: http://localhost:8000/demo → Explorar → ${SVC}"
