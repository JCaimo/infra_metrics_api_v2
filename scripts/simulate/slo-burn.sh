#!/usr/bin/env bash
# Simula el consumo del error budget: crea un incidente ya resuelto, con
# duración real, para que el uptime y el presupuesto de error bajen de forma
# visible — sin tener que esperar a que un incidente real ocurra.
#
# Uso:
#   ./slo-burn.sh                        # 20 minutos de SEV1 en un servicio al azar
#   ./slo-burn.sh svc_checkout 45 sev1    # 45 minutos de SEV1
#   ./slo-burn.sh svc_checkout 20 sev2    # SEV2 cuenta la mitad (factor 0.5)
#
# Variables: API_URL, WRITER_KEY

set -euo pipefail
cd "$(dirname "$0")"
source ./common.sh

require_api; require_jq

SVC="${1:-}"
MINUTES="${2:-20}"
SEV="${3:-sev1}"

if [[ -z "$SVC" ]]; then
  SVC=$(pick_service)
  [[ -z "$SVC" ]] && { fail "No hay servicios en el catálogo. Corré el seed primero."; exit 1; }
fi

heading "Consumiendo error budget — ${SVC}"

step "Uptime y budget ANTES:"
BEFORE=$(api_get "/api/v1/services/${SVC}/availability" "$READER_KEY")
echo "$BEFORE" | jq -r '.data | "  uptime:  \(.uptime_percentage)%\n  slo:     \(.slo_status)\n  budget:  \(.error_budget_remaining_pct)% restante"'

# El incidente empezó hace (MINUTES + 5) minutos y se resolvió hace 5 minutos.
# Así queda completamente dentro del día de hoy y ya resuelto.
STARTED=$(offset_iso "-$(( MINUTES + 5 )) minutes")
RESOLVED=$(offset_iso "-5 minutes")

echo ""
step "Creando un incidente ${SEV} de ${MINUTES} minutos (ya resuelto)..."
INC_BODY=$(jq -n --arg svc "$SVC" --arg sev "$SEV" --arg at "$STARTED" \
  '{service_id:$svc, title:"Incidente simulado para consumir error budget",
    severity:$sev, source:"slo-burn.sh", started_at:$at}')
INC=$(api_post "/api/v1/incidents" "$WRITER_KEY" "$INC_BODY")
INC_ID=$(echo "$INC" | jq -r '.data.id')

api_patch "/api/v1/incidents/${INC_ID}" "$WRITER_KEY" \
  "$(jq -n --arg at "$RESOLVED" '{status:"resolved", resolved_at:$at}')" >/dev/null
ok "Incidente ${INC_ID} creado y resuelto"

sleep 1
echo ""
step "Uptime y budget DESPUÉS:"
AFTER=$(api_get "/api/v1/services/${SVC}/availability" "$READER_KEY")
echo "$AFTER" | jq -r '.data | "  uptime:  \(.uptime_percentage)%\n  slo:     \(.slo_status)\n  budget:  \(.error_budget_remaining_pct)% restante"'

echo ""
FACTOR="1.0 (cuenta completo)"
[[ "$SEV" == "sev2" ]] && FACTOR="0.5 (cuenta la mitad)"
[[ "$SEV" != "sev1" && "$SEV" != "sev2" ]] && FACTOR="0 (no descuenta nada)"
info "Severidad ${SEV} → factor de impacto: ${FACTOR}"
info "El presupuesto mensual total es 43.2 minutos (0.1% de 30 días)."
info "Verlo en la demo: http://localhost:8000/demo → Explorar → ${SVC}"
