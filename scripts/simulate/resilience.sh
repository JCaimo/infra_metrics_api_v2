#!/usr/bin/env bash
# Orquesta las dos demostraciones de resiliencia más importantes del
# proyecto: qué pasa cuando cae el cache, y qué pasa cuando cae la base.
#
# Requiere estar en el directorio api/ del proyecto (o pasarlo por variable),
# porque usa docker compose directamente.
#
# Uso:
#   ./resilience.sh cache     # apaga Redis, muestra que la API sigue viva
#   ./resilience.sh db        # apaga Postgres, muestra live=200 / ready=503
#   ./resilience.sh both      # las dos, en secuencia
#
# Variables: API_URL, COMPOSE_DIR (default: ../../api relativo a este script)

set -uo pipefail
cd "$(dirname "$0")"
source ./common.sh

require_api; require_jq

COMPOSE_DIR="${COMPOSE_DIR:-$(cd ../../api 2>/dev/null && pwd)}"
if [[ -z "$COMPOSE_DIR" ]] || ! [[ -f "${COMPOSE_DIR}/docker-compose.yml" ]]; then
  fail "No encuentro docker-compose.yml. Corré esto desde el repo, o seteá COMPOSE_DIR."
  exit 1
fi

compose() { (cd "$COMPOSE_DIR" && docker compose "$@"); }

demo_cache() {
  heading "Resiliencia — cache caído"

  step "Apagando Redis..."
  compose stop cache >/dev/null 2>&1
  sleep 2

  step "Consultando /health/ready..."
  READY=$(curl -s "${API}/health/ready")
  STATUS=$(echo "$READY" | jq -r '.status')
  CACHE_STATUS=$(echo "$READY" | jq -r '.checks[] | select(.name=="cache") | .status')

  if [[ "$STATUS" == "ready" && "$CACHE_STATUS" == "degraded" ]]; then
    ok "status: ready · cache: degraded — EXACTAMENTE lo esperado"
  else
    warn "status: ${STATUS} · cache: ${CACHE_STATUS} — revisar"
  fi

  step "¿La API sigue respondiendo datos reales?"
  CODE=$(curl -s -o /dev/null -w "%{http_code}" -H "X-API-Key: ${READER_KEY}" "${API}/api/v1/services")
  [[ "$CODE" == "200" ]] && ok "200 OK — la API sirve sin cache, solo más lento" \
                          || fail "esperaba 200, vino ${CODE}"

  echo ""
  step "Restaurando Redis..."
  compose start cache >/dev/null 2>&1
  sleep 2
  ok "Redis restaurado"
}

demo_db() {
  heading "Resiliencia — base de datos caída"
  warn "Esto es más lento: Postgres tarda unos segundos en apagar limpio."

  step "Apagando Postgres..."
  compose stop db >/dev/null 2>&1
  sleep 3

  step "Consultando /health/live (no debe tocar la base)..."
  LIVE_CODE=$(curl -s -o /dev/null -w "%{http_code}" "${API}/health/live")
  [[ "$LIVE_CODE" == "200" ]] && ok "200 — el proceso sigue vivo, liveness no depende de la base" \
                               || fail "esperaba 200, vino ${LIVE_CODE}"

  step "Consultando /health/ready (sí depende de la base)..."
  READY_CODE=$(curl -s -o /dev/null -w "%{http_code}" "${API}/health/ready")
  [[ "$READY_CODE" == "503" ]] && ok "503 — correctamente fuera de rotación" \
                                || warn "esperaba 503, vino ${READY_CODE} (puede tardar unos segundos más)"

  echo ""
  info "Esto es la razón de separar liveness de readiness: si ambos"
  info "estuvieran en un solo endpoint dependiente de la base, ECS mataría"
  info "la task entera en vez de solo sacarla de rotación temporalmente."

  echo ""
  step "Restaurando Postgres..."
  compose start db >/dev/null 2>&1
  sleep 5
  ok "Postgres restaurado (puede tardar unos segundos más en aceptar conexiones)"
}

case "${1:-}" in
  cache) demo_cache ;;
  db)    demo_db ;;
  both)  demo_cache; echo ""; demo_db ;;
  *)
    echo "Uso: $0 {cache|db|both}"
    exit 1
    ;;
esac
