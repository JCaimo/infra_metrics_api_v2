#!/usr/bin/env bash
# Dispara requests en paralelo hasta provocar un 429, para demostrar el
# rate limiter en vivo.
#
# Uso:
#   ./rate-limit.sh           # 150 requests en paralelo (alcanza en local)
#   ./rate-limit.sh 400       # más requests si tu límite es más alto
#
# Nota: esto NO mide capacidad — para eso está scripts/loadtest.js. Este
# script existe solo para mostrar el 429 con formato RFC 7807 en vivo.

set -euo pipefail
cd "$(dirname "$0")"
source ./common.sh

require_api

N="${1:-150}"

heading "Provocando el rate limiter — ${N} requests en paralelo"
info "Límite configurado en local: normalmente 6000/min por API key,"
info "así que esto puede no alcanzar a disparar un 429 salvo que hayas"
info "bajado el límite. Si no ves ningún 429, subí N o bajá"
info "RATE_LIMIT_READ_PER_MINUTE en tu .env."

TMPFILE=$(mktemp)
trap 'rm -f "$TMPFILE"' EXIT

step "Disparando..."
for i in $(seq 1 "$N"); do
  curl -s -o /dev/null -w "%{http_code}\n" -H "X-API-Key: ${READER_KEY}" \
    "${API}/api/v1/services" &
done | tee "$TMPFILE" | tail -0
wait

echo ""
step "Resultado:"
TOTAL=$(wc -l < "$TMPFILE" | tr -d ' ')
OK_COUNT=$(grep -c "^200$" "$TMPFILE" || true)
LIMITED=$(grep -c "^429$" "$TMPFILE" || true)
OTHER=$(( TOTAL - OK_COUNT - LIMITED ))

printf "  200 OK:        %s\n" "$OK_COUNT"
printf "  429 Limited:   %s\n" "$LIMITED"
[[ "$OTHER" -gt 0 ]] && printf "  Otros códigos: %s\n" "$OTHER"

echo ""
if [[ "$LIMITED" -gt 0 ]]; then
  ok "El rate limiter disparó ${LIMITED} veces."
  step "Un 429 real, con su formato de error:"
  curl -s -H "X-API-Key: ${READER_KEY}" "${API}/api/v1/services" \
    -o /dev/null -w "" 2>/dev/null || true
  for i in $(seq 1 30); do
    CODE=$(curl -s -o /tmp/rl_body.json -w "%{http_code}" -H "X-API-Key: ${READER_KEY}" "${API}/api/v1/services")
    if [[ "$CODE" == "429" ]]; then
      jq . /tmp/rl_body.json 2>/dev/null | sed 's/^/    /'
      rm -f /tmp/rl_body.json
      break
    fi
  done
else
  warn "No se disparó ningún 429 con ${N} requests."
  info "Probá con más requests, o bajá el límite temporalmente:"
  info "  RATE_LIMIT_READ_PER_MINUTE=50 docker compose up -d"
fi
