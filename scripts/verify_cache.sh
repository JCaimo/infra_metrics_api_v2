#!/usr/bin/env bash
# Verificación del cache: mide hit vs miss de forma aislada.
#
# El load test no sirve para esto. Con un dataset chico y Redis local, la
# diferencia entre hit y miss (2-3 ms) queda enterrada en el ruido. Acá medimos
# secuencialmente y leemos los contadores reales que expone la aplicación.
#
# Uso:  ./scripts/verify_cache.sh [API_URL] [API_KEY]

set -uo pipefail

API="${1:-http://localhost:8000}"
KEY="${2:-local-reader-key}"
H="X-API-Key: ${KEY}"

# El docker-compose.yml vive en api/, no en la raíz. Nos ubicamos ahí para que
# los comandos de inspección de Redis funcionen sin importar desde dónde se
# invoque el script.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_DIR="$(cd "${SCRIPT_DIR}/../api" 2>/dev/null && pwd || echo "")"

compose() {
  [[ -z "$COMPOSE_DIR" ]] && return 1
  (cd "$COMPOSE_DIR" && docker compose "$@") 2>/dev/null
}

# Lee un contador de Prometheus. Devuelve 0 si la serie todavía no existe:
# los counters de prometheus_client solo aparecen tras el primer incremento,
# así que ausente y cero son lo mismo.
read_counter() {
  local result="$1"
  curl -s "${API}/metrics" \
    | grep "^cache_operations_total{operation=\"get\",result=\"${result}\"}" \
    | awk '{print $2}' \
    | cut -d. -f1
}

counter_or_zero() {
  local v
  v=$(read_counter "$1")
  echo "${v:-0}"
}

echo "═══════════════════════════════════════════════════════"
echo "  Verificación del cache — ${API}"
echo "═══════════════════════════════════════════════════════"
echo ""

if ! curl -sf "${API}/health/live" >/dev/null; then
  echo "  ERROR: la API no responde en ${API}"
  exit 1
fi

before_hit=$(counter_or_zero hit)
before_miss=$(counter_or_zero miss)
echo "Contadores iniciales:  hit=${before_hit}  miss=${before_miss}"
echo ""

# Rango histórico nuevo en cada corrida, para garantizar un miss inicial.
MONTH=$(printf "%02d" $(( (RANDOM % 6) + 1 )))
URL="${API}/api/v1/services/svc_checkout/availability?from=2026-${MONTH}-01&to=2026-${MONTH}-28&granularity=day"

echo "── Latencia: primera lectura vs repeticiones ──"

miss_time=$(curl -s -o /dev/null -w "%{time_total}" -H "$H" "$URL")
printf "  miss   : %ss\n" "$miss_time"

hit_total=0
for i in 1 2 3 4 5; do
  t=$(curl -s -o /dev/null -w "%{time_total}" -H "$H" "$URL")
  printf "  hit %d  : %ss\n" "$i" "$t"
  hit_total=$(awk -v a="$hit_total" -v b="$t" 'BEGIN{print a+b}')
done
avg_hit=$(awk -v t="$hit_total" 'BEGIN{printf "%.6f", t/5}')

echo ""
echo "── Contadores después ──"
after_hit=$(counter_or_zero hit)
after_miss=$(counter_or_zero miss)

d_hit=$(( after_hit - before_hit ))
d_miss=$(( after_miss - before_miss ))

echo "  hits nuevos   : ${d_hit}"
echo "  misses nuevos : ${d_miss}"

if [[ $(( d_hit + d_miss )) -gt 0 ]]; then
  rate=$(awk -v h="$d_hit" -v m="$d_miss" 'BEGIN{printf "%.1f", 100*h/(h+m)}')
  echo "  hit rate      : ${rate}%  (esperado ~83%: 5 hits de 6 lecturas)"
fi

echo ""
echo "── Hit rate acumulado del proceso ──"
if [[ $(( after_hit + after_miss )) -gt 0 ]]; then
  total_rate=$(awk -v h="$after_hit" -v m="$after_miss" 'BEGIN{printf "%.1f", 100*h/(h+m)}')
  echo "  ${total_rate}%   (${after_hit} hits / $(( after_hit + after_miss )) lecturas)"
  echo ""
  echo "  Este es el número que valida docs/CAPACITY.md, que asume 90%."
  echo "  Para un valor representativo, medilo bajo tráfico variado y sostenido."
fi

echo ""
echo "── Estado de Redis ──"
if compose ps cache >/dev/null 2>&1; then
  n_avail=$(compose exec -T cache redis-cli --raw KEYS 'avail:*' | grep -c . || echo 0)
  n_svc=$(compose exec -T cache redis-cli --raw KEYS 'svc:*' | grep -c . || echo 0)
  echo "  claves avail:*  ${n_avail}"
  echo "  claves svc:*    ${n_svc}"

  first_key=$(compose exec -T cache redis-cli --raw KEYS 'avail:*' | head -1 | tr -d '\r')
  if [[ -n "$first_key" ]]; then
    ttl=$(compose exec -T cache redis-cli TTL "$first_key" | tr -d '\r')
    echo ""
    echo "  TTL de una clave de disponibilidad: ${ttl}s"
    echo "    esperado: ~86400 si el rango esta cerrado, ~30 si incluye hoy"
  fi
else
  echo "  (docker compose no encontrado en ${COMPOSE_DIR:-<no resuelto>})"
fi

echo ""
echo "═══════════════════════════════════════════════════════"
echo "  VEREDICTO"
echo "═══════════════════════════════════════════════════════"

speedup=$(awk -v m="$miss_time" -v h="$avg_hit" 'BEGIN{ if (h>0) printf "%.1f", m/h; else print "0" }')
fast_enough=$(awk -v s="$speedup" 'BEGIN{ print (s >= 2) ? 1 : 0 }')

# La LATENCIA es el criterio primario, no los contadores. Con varios workers de
# gunicorn, GET /metrics lo atiende un worker distinto al que sirvio los datos,
# asi que los contadores pueden no reflejar lo que acaba de pasar. La latencia,
# en cambio, no miente: si los hits son consistentemente mas rapidos, el cache
# esta sirviendo.
if [[ "$fast_enough" -eq 1 ]]; then
  echo "  El cache FUNCIONA."
  echo "    miss ${miss_time}s  ->  hit promedio ${avg_hit}s"
  echo "    aceleracion: ${speedup}x"
  if [[ "$d_hit" -ge 4 ]]; then
    echo "    contadores: ${d_hit} hits nuevos (coinciden)"
  else
    echo ""
    echo "    Nota: los contadores muestran ${d_hit} hits nuevos, menos de lo"
    echo "    esperado. Con varios workers de gunicorn, /metrics lo atiende un"
    echo "    proceso distinto al que sirvio los datos. Si PROMETHEUS_MULTIPROC_DIR"
    echo "    esta seteado los contadores deberian agregarse; si no, es esperable."
  fi
  echo ""
  echo "  Esto sostiene el supuesto de docs/CAPACITY.md: con 90% de hit rate,"
  echo "  de 10.000 RPS solo ~1.000 llegan a Postgres."
else
  echo "  REVISAR: los hits no son mas rapidos que el miss (${speedup}x)."
  echo ""
  echo "  Diagnostico:"
  echo "    1. Redis arriba?      (cd api && docker compose ps cache)"
  echo "    2. La app conecto?    (cd api && docker compose logs api | grep cache_)"
  echo "    3. Hay claves?        (cd api && docker compose exec cache redis-cli KEYS '*')"
  echo "    4. TTL muy corto?     revisar cache_ttl_closed_window en config.py"
fi
