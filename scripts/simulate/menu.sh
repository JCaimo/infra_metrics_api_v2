#!/usr/bin/env bash
# Menú interactivo de todos los escenarios de simulación.
#
# Uso: ./menu.sh
#
# Pensado para la defensa: en vez de recordar comandos, elegís un número.

cd "$(dirname "$0")"
source ./common.sh

require_api

clear 2>/dev/null || true
heading "Simulador de escenarios — Infra Metrics API"
echo ""
echo "  1) Deploy exitoso a un servicio al azar"
echo "  2) Deploy que falla"
echo "  3) Demostrar idempotencia (mismo commit dos veces)"
echo "  4) Ciclo de vida completo de un incidente (SEV1, abrir→mitigar→resolver)"
echo "  5) Abrir un incidente SEV3 (no debe afectar el uptime)"
echo "  6) Escenario estrella: deploy que causa un incidente correlacionado"
echo "  7) Consumir error budget (incidente de 20 minutos, ya resuelto)"
echo "  8) Provocar el rate limiter"
echo "  9) Resiliencia: apagar el cache"
echo " 10) Resiliencia: apagar la base de datos"
echo "  0) Salir"
echo ""
read -rp "Elegí una opción: " OPT

case "$OPT" in
  1) ./deploy.sh ;;
  2) read -rp "Servicio (enter = al azar): " s; ./deploy.sh "$s" failed ;;
  3) ./deploy.sh "" --idempotent ;;
  4) read -rp "Servicio (enter = al azar): " s; ./incident.sh "$s" sev1 ;;
  5) read -rp "Servicio (enter = al azar): " s; ./incident.sh "$s" sev3 ;;
  6) read -rp "Servicio (enter = al azar): " s; ./deploy-then-incident.sh "$s" ;;
  7) read -rp "Servicio (enter = al azar): " s; ./slo-burn.sh "$s" 20 sev1 ;;
  8) ./rate-limit.sh ;;
  9) ./resilience.sh cache ;;
 10) ./resilience.sh db ;;
  0) exit 0 ;;
  *) fail "Opción inválida" ;;
esac

echo ""
read -rp "Presioná enter para volver al menú (o Ctrl+C para salir)... " _
exec "$0"
