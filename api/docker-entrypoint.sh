#!/bin/sh
# Entrypoint del contenedor.
#
# Prepara el directorio de métricas multiproceso ANTES de arrancar gunicorn.
# El directorio debe estar vacío en cada arranque: archivos de una ejecución
# previa harían que los contadores arranquen con valores viejos.
set -e

if [ -n "${PROMETHEUS_MULTIPROC_DIR}" ]; then
  rm -rf "${PROMETHEUS_MULTIPROC_DIR}"
  mkdir -p "${PROMETHEUS_MULTIPROC_DIR}"
fi

exec "$@"
