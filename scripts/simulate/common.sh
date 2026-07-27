#!/usr/bin/env bash
# Funciones compartidas por todos los scripts de simulación.
#
# Se importa con: source "$(dirname "$0")/common.sh"
# No se ejecuta solo.

# ── Configuración (sobreescribible por variables de entorno) ──
API="${API_URL:-http://localhost:8000}"
READER_KEY="${READER_KEY:-local-reader-key}"
WRITER_KEY="${WRITER_KEY:-local-writer-key}"
ADMIN_KEY="${ADMIN_KEY:-local-admin-key}"

# ── Colores ──
if [[ -t 1 ]]; then
  C_RESET=$'\033[0m'; C_BOLD=$'\033[1m'
  C_GREEN=$'\033[32m'; C_RED=$'\033[31m'; C_YELLOW=$'\033[33m'
  C_BLUE=$'\033[34m'; C_CYAN=$'\033[36m'; C_GRAY=$'\033[90m'
else
  C_RESET=""; C_BOLD=""; C_GREEN=""; C_RED=""; C_YELLOW=""; C_BLUE=""; C_CYAN=""; C_GRAY=""
fi

heading() { printf "\n%s%s══ %s ══%s\n" "$C_BOLD" "$C_CYAN" "$1" "$C_RESET"; }
step()    { printf "%s→%s %s\n" "$C_BLUE" "$C_RESET" "$1"; }
ok()      { printf "  %s✓%s %s\n" "$C_GREEN" "$C_RESET" "$1"; }
warn()    { printf "  %s!%s %s\n" "$C_YELLOW" "$C_RESET" "$1"; }
fail()    { printf "  %s✗%s %s\n" "$C_RED" "$C_RESET" "$1"; }
info()    { printf "  %s%s%s\n" "$C_GRAY" "$1" "$C_RESET"; }

# ── Verificar que la API responda antes de hacer nada ──
require_api() {
  if ! curl -sf "${API}/health/live" >/dev/null 2>&1; then
    fail "La API no responde en ${API}"
    info "Levantala con: cd api && docker compose up -d"
    exit 1
  fi
}

require_jq() {
  command -v jq >/dev/null 2>&1 || { fail "Este script necesita 'jq'. Instalalo con: brew install jq"; exit 1; }
}

# ── Aritmética de fechas portable (macOS/BSD y Linux/GNU) ──
#
# now_iso                  -> timestamp actual en UTC, formato ISO 8601
# offset_iso "-30 minutes" -> timestamp con el offset aplicado
#
# BSD date (macOS) y GNU date (Linux) tienen sintaxis distinta para
# aritmética de fechas. Se prueba GNU primero (más común en CI) y se cae
# a BSD si falla — así el script funciona igual en tu Mac que en un runner
# de GitHub Actions.
now_iso() { date -u +"%Y-%m-%dT%H:%M:%SZ"; }

offset_iso() {
  local expr="$1"  # ej: "-30 minutes", "+2 hours", "-3 days"
  local out
  out=$(date -u -d "$expr" +"%Y-%m-%dT%H:%M:%SZ" 2>/dev/null) && { echo "$out"; return; }

  # Fallback BSD: traducir "-30 minutes" -> "-30M", "+2 hours" -> "+2H", etc.
  local sign amount unit flag
  read -r sign amount unit <<< "$(echo "$expr" | sed -E 's/^([+-]?)([0-9]+) ?(minute|minutes|hour|hours|day|days)$/\1 \2 \3/')"
  case "$unit" in
    minute*) flag="M" ;;
    hour*)   flag="H" ;;
    day*)    flag="d" ;;
    *) fail "offset_iso: no entiendo '$expr'"; exit 1 ;;
  esac
  [[ -z "$sign" ]] && sign="+"
  date -u -v"${sign}${amount}${flag}" +"%Y-%m-%dT%H:%M:%SZ"
}

# ── Llamadas a la API con manejo de error consistente ──
#
# api_get "/ruta" "$KEY"
# api_post "/ruta" "$KEY" '{"json":"body"}'
# api_patch "/ruta" "$KEY" '{"json":"body"}'
#
# Devuelven el body por stdout. Si la API respondió un error, lo muestran
# formateado (RFC 7807) y devuelven código de salida 1.

_api_call() {
  local method="$1" path="$2" key="$3" body="${4:-}"
  local args=(-s -w "\n%{http_code}" -X "$method" -H "X-API-Key: ${key}")
  [[ -n "$body" ]] && args+=(-H "Content-Type: application/json" -d "$body")
  local response status content
  response=$(curl "${args[@]}" "${API}${path}")
  status=$(echo "$response" | tail -n1)
  content=$(echo "$response" | sed '$d')

  if [[ "$status" -ge 400 ]]; then
    fail "HTTP ${status} en ${method} ${path}"
    echo "$content" | jq -r '"    " + (.title // "Error") + " — " + (.detail // "sin detalle")' >&2
    local trace
    trace=$(echo "$content" | jq -r '.trace_id // empty')
    [[ -n "$trace" ]] && info "    trace_id: ${trace}"
    return 1
  fi
  echo "$content"
}

api_get()   { _api_call GET   "$1" "$2"; }
api_post()  { _api_call POST  "$1" "$2" "$3"; }
api_patch() { _api_call PATCH "$1" "$2" "$3"; }

# ── Elegir un servicio del catálogo si no se especificó ninguno ──
pick_service() {
  api_get "/api/v1/services?page_size=1" "$READER_KEY" | jq -r '.data[0].id // empty'
}
