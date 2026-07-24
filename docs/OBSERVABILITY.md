# Observabilidad

> El challenge pide *"SLOs/SLIs, estrategia de alertas, distributed tracing.
> **No solo nombrar herramientas**"*. Este documento intenta responder a esa
> aclaración: cada umbral tiene un cálculo detrás y cada alarma tiene una razón
> para despertar a alguien — o para no hacerlo.

---

## 1. Principio: alertar por síntomas, no por causas

**Una alarma que no requiere acción humana no debería existir.** Cada alerta
falsa erosiona la confianza en todas las demás; después de tres semanas de
ruido, nadie mira la que importa.

| No alerto por | Sí alerto por |
|---|---|
| CPU al 90% | Latencia p99 fuera del SLO |
| Memoria al 85% | Tasa de errores 5xx |
| Disco al 70% | Cero targets sanos |
| Cache miss rate alto | Error budget quemándose rápido |

Una CPU al 90% con latencia normal **no es un incidente**: es capacidad bien
aprovechada. El autoscaling ya se está encargando.

Las métricas de causa (CPU, memoria, conexiones) están en el dashboard para
*diagnosticar* cuando ya hay un síntoma. Sólo dos de ellas paginan, y por una
razón específica que explico más abajo.

---

## 2. SLIs y SLOs

### SLI 1 — Disponibilidad

```
proporción de requests que no fallan por nuestra culpa

  = (total − 5xx) / total
```

**SLO: 99,9% en ventana móvil de 30 días.**

Los 4xx **no cuentan**: un cliente que manda un rango inválido y recibe un 400
está recibiendo el servicio correctamente. Contarlos como fallas nuestras
incentivaría a devolver 200 con errores adentro, que es exactamente lo contrario
de lo que quiero.

### SLI 2 — Latencia

```
p99 del tiempo de respuesta medido en el ALB (TargetResponseTime)
```

**SLO: p99 < 300 ms.**

Se mide en el ALB, no en la aplicación: es lo que **percibe el cliente**,
incluyendo tiempo de cola. Una app que responde en 5 ms mientras las requests
esperan 400 ms en cola no está cumpliendo nada.

#### De dónde sale el número 300

| Componente | Presupuesto |
|---|---:|
| ALB + red | 5 ms |
| Middleware (trace, auth, rate limit) | 8 ms |
| Query a la réplica (cache miss) | 25 ms |
| Serialización Pydantic | 10 ms |
| gzip | 4 ms |
| **Peor caso realista** | **52 ms** |
| **Margen sobre el SLO** | **248 ms (83%)** |

El SLO es ~6× el peor caso calculado. **Deliberado**: cubre GC pauses, cold
starts de tasks nuevas, y variabilidad del multi-tenant de Fargate. Un SLO
apretado contra el caso ideal genera alertas por ruido, no por problemas.

---

## 3. Error budget

```
SLO 99,9%  →  budget 0,1%  →  43,2 minutos de falla por mes
```

Ese número es la herramienta de negociación más útil que tiene el equipo:

- **Budget sano** → se puede desplegar agresivamente, tomar riesgos, experimentar.
- **Budget consumido** → freeze de features hasta recuperar; el trabajo pasa a
  ser confiabilidad.

Convierte "¿deployamos el viernes?" de una discusión de opiniones en una
consulta a un número.

### Burn rate: por qué alerto sobre la velocidad, no sobre el total

Un umbral fijo ("más de 100 errores en 5 minutos") tiene dos problemas: es
ciego al volumen (100 errores sobre 1M es distinto que sobre 1.000) y no
distingue un pico transitorio de una degradación sostenida.

El **burn rate** mide a qué velocidad se consume el budget respecto de la
sostenible:

| Burn | Tasa de error | Budget agotado en | Ventana | Acción |
|---:|---:|---|---|---|
| **14,4** | 1,44% | 2,1 días | 1 h | **Paginar** |
| **6** | 0,60% | 5 días | 6 h | **Paginar** |
| 3 | 0,30% | 10 días | 24 h | Ticket |
| 1 | 0,10% | 30 días | 72 h | Revisar |

A 10k RPS, un burn de 14,4 son **144 errores por segundo**. Eso es un incidente
real, no ruido.

> **Por qué 14,4**: consume el budget mensual completo en ~2 días. Es el valor
> de la SRE Workbook de Google. Alerta rápido sin dispararse por un pico de
> 30 segundos.

### Implementación

Dos alarmas con ventanas distintas — la rápida detecta caídas agudas, la lenta
detecta degradaciones sostenidas que la rápida no alcanza a acumular:

```hcl
# CRÍTICO — fast burn
threshold           = 1.44    # 14.4 × 0.1%
evaluation_periods  = 2       # 2 períodos de 5 min
datapoints_to_alarm = 2       # ambos deben violar

# WARNING — slow burn
threshold           = 0.6     # 6 × 0.1%
evaluation_periods  = 6       # 30 min de ventana
datapoints_to_alarm = 5       # tolera 1 período limpio
```

`datapoints_to_alarm < evaluation_periods` en la lenta: un solo período limpio
no debe apagar una degradación sostenida.

---

## 4. Catálogo de alarmas

### Critical — despiertan a alguien

| Alarma | Umbral | Por qué justifica una llamada a las 3am |
|---|---|---|
| `slo-error-budget-fast-burn` | >1,44% de 5xx, 10 min | Los clientes ven errores ahora |
| `slo-latency-p99` | p99 >300 ms, 15 min | El SLO se está violando |
| `no-healthy-targets` | 0 targets, 2 min | **La API está caída** |
| `db-connections-high` | >80% de max_connections | Agotar el pool causa fallas en cascada |

**`db-connections-high` es la excepción a "no alertar por causas".** Está acá
porque es *predictivo con acción clara*: cuando las conexiones se agotan, los
errores aparecen en cascada y de golpe. Para cuando el síntoma se ve, ya es
tarde. La acción es concreta y está en el runbook.

`no-healthy-targets` usa `treat_missing_data = "breaching"`: si CloudWatch no
tiene datos de targets sanos, la interpretación segura es que no hay ninguno.

### Warning — notifican en horario laboral

| Alarma | Umbral | Por qué NO despierta a nadie |
|---|---|---|
| `slo-error-budget-slow-burn` | >0,6%, 30 min | Consume budget, pero hay días de margen |
| `latency-p50-degraded` | p50 >100 ms | Señal temprana; el SLO todavía se cumple |
| `degraded-capacity` | Menos tasks que el mínimo | El autoscaling ya está reaccionando |
| `autoscaling-at-max` | ≥90% de max_capacity | Sin margen, pero funcionando |
| `db-cpu-high` | >80%, 15 min | Con réplica y cache hay margen |
| `db-replica-lag` | >30 s | Lecturas desactualizadas, no erróneas |
| `db-storage-low` | <10 GiB libres | El autoscaling de storage cubre el corto plazo |
| `precompute-job-failed` | Cualquier ERROR | **La API sigue funcionando** (calcula al vuelo) |

`precompute-job-failed` merece una nota: sin él, el job puede fallar en
silencio durante días. La API responde igual, pero cada vez más lento y con más
carga en la base, hasta que la latencia se degrada por una causa que nadie
conecta con un job de las 00:30.

---

## 5. Logs estructurados

Un evento JSON por línea, listo para CloudWatch Insights sin parsing:

```json
{
  "timestamp": "2026-07-22T14:32:01.482Z",
  "level": "INFO",
  "message": "request_completed",
  "service": "infra-metrics-api",
  "environment": "production",
  "trace_id": "0af7651916cd43dd8448eb211c80319c",
  "method": "GET",
  "endpoint": "/api/v1/services/{service_id}/availability",
  "status_code": 200,
  "duration_ms": 12.4,
  "principal": "a3f5c21b",
  "role": "reader",
  "sampled": true
}
```

### `endpoint` es el template, no la URL

```
/api/v1/services/{service_id}/availability     ← esto
/api/v1/services/svc_checkout/availability     ← NO esto
```

Con la URL concreta, cada `service_id` genera una serie temporal nueva en
Prometheus. Con 500 servicios × 4 endpoints × 5 status codes = 10.000 series
para lo que deberían ser 20. **La explosión de cardinalidad es la forma más
común de romper un sistema de métricas.** Hay un test que lo verifica.

### Sampling: 10% de los éxitos, 100% de lo que importa

A 10k RPS, un log por request son 13.140 GB/mes = **$6.570 sólo de ingesta**
(ver `COST.md`).

```python
def _should_log(status_code, elapsed):
    if status_code >= 400:  return True   # todos los errores
    if elapsed >= 1.0:      return True   # todas las requests lentas
    return random.random() < 0.1          # 10% del resto
```

**Por qué 10% y no 1%**: cuando alguien reporta "falló una request hace 20
minutos, acá está el trace_id", quiero encontrarla. Con 1%, hay 99% de
probabilidad de que ese log no exista. Los errores siempre se guardan, pero a
veces el problema es una request que devolvió 200 lentamente.

Costo con este esquema: **$664/mes**. Ahorro de $5.900 sin perder capacidad de
diagnóstico.

### Correlación por `trace_id`

El middleware respeta el trace entrante (`X-Amzn-Trace-Id` del ALB o
`X-Request-Id`) y lo devuelve en `X-Trace-Id`. Además aparece en **todos los
errores RFC 7807**:

```json
{ "type": ".../invalid-time-range", "status": 400,
  "trace_id": "0af7651916cd43dd8448eb211c80319c" }
```

El flujo completo: un consumidor reporta un error → te pasa el `trace_id` →
una query en Insights encuentra la request exacta con su latencia, su principal
y su stack trace.

```
fields @timestamp, level, message, status_code, duration_ms
| filter trace_id = "0af7651916cd43dd8448eb211c80319c"
| sort @timestamp asc
```

---

## 6. Métricas Prometheus

`GET /metrics` — **telemetría del servicio**, conceptualmente distinta de los
endpoints de dominio (que exponen métricas *de infraestructura* como datos de
negocio). Confundir las dos cosas es un error común.

| Métrica | Tipo | Para qué |
|---|---|---|
| `http_requests_total{method,endpoint,status_code}` | Counter | Tráfico y tasa de error |
| `http_request_duration_seconds{method,endpoint}` | Histogram | Percentiles de latencia |
| `cache_operations_total{operation,result}` | Counter | **Hit rate real** |
| `availability_computations_total{source}` | Counter | Efectividad del precómputo |
| `db_pool_connections_in_use{engine}` | Gauge | Saturación del pool |
| `precompute_job_last_success_timestamp` | Gauge | Antigüedad del último precómputo |

### Agregación entre workers

Gunicorn corre varios workers, cada uno un **proceso independiente con su propia
memoria**. Sin configuración especial, `GET /metrics` devuelve los contadores de
*un worker al azar*, no del servicio.

En local con 2 workers ya es confuso. En producción, con **21 tasks × 2 workers
= 42 procesos**, cada scrape vería 1/42 de la actividad real — las métricas
serían basura, y las alarmas construidas sobre ellas también.

La solución es el modo multiproceso de `prometheus_client`: los workers escriben
a archivos mmap en un directorio compartido y el endpoint los agrega al momento
del scrape.

```
PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus_multiproc
```

Tres detalles que hacen falta para que funcione bien:

1. **El directorio se limpia en cada arranque** (`docker-entrypoint.sh`), o los
   contadores empezarían con valores de la ejecución anterior.
2. **Hook `child_exit` en gunicorn**: con `max_requests=10000` reciclando
   workers, sin limpiar los archivos de procesos muertos sus contadores
   seguirían sumando al total para siempre.
3. **Los gauges declaran `multiprocess_mode`**, y la elección tiene semántica:

   | Métrica | Modo | Por qué |
   |---|---|---|
   | `db_pool_connections_in_use` | `livesum` | Cada worker tiene su pool; lo que importa es el **total** contra `max_connections` de RDS |
   | `precompute_job_last_success_timestamp` | `max` | Interesa la corrida **más reciente**, no la suma |

> Este bug apareció al verificar el cache: los tiempos mostraban hits claros
> (2,3 ms contra 37,7 ms del miss) pero `cache_operations_total` no se movía.
> La latencia no mentía; los contadores sí, porque `/metrics` lo atendía un
> worker distinto al que había servido los datos.

Los buckets del histograma están elegidos alrededor del SLO, no por defecto:

```python
buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.5, 5.0)
                                              ↑ el SLO cae en un límite exacto
```

`cache_operations_total` es la métrica que valida el supuesto central de toda
la arquitectura: **si el hit rate no es ~90%, el cálculo de `CAPACITY.md` no
se sostiene.**

---

## 6b. Grafana en desarrollo local

El stack incluye **Prometheus y Grafana** en un perfil separado de Docker
Compose:

```bash
cd api && docker compose --profile observability up -d
# Grafana:    http://localhost:3000
# Prometheus: http://localhost:9090
```

### Por qué existe, y qué NO reemplaza

**En AWS, CloudWatch sigue siendo necesario.** No es una preferencia: es una
restricción.

- Las métricas de infraestructura —`TargetResponseTime` del ALB,
  `DatabaseConnections` de RDS, `RunningTaskCount` de ECS— **solo existen en
  CloudWatch**. No hay forma de que Prometheus las obtenga.
- **Las alarmas que disparan el rollback automático de CodeDeploy son alarmas
  de CloudWatch.** Es el único mecanismo que ECS y CodeDeploy entienden.
- Los logs de las tasks van a CloudWatch Logs vía el driver `awslogs`.

**La arquitectura correcta en AWS es CloudWatch como fuente de datos y Grafana
como capa de visualización**, que es lo que hacen los equipos que trabajan con
Grafana sobre AWS:

```
Métricas de AWS (ALB, RDS, ECS) ──> CloudWatch ──┐
                                                  ├──> Grafana
/metrics de la app (Prometheus)  ────────────────┘
```

Grafana Cloud o Amazon Managed Grafana leen CloudWatch como datasource, y
además pueden scrapear el `/metrics` que la aplicación ya expone.

### Qué aporta el stack local

1. **Validar la instrumentación antes de desplegar.** Si una métrica no aparece
   en el dashboard local, tampoco va a aparecer en producción.
2. **Desarrollar dashboards sin depender de AWS**, y versionarlos como código.
3. **Reglas de grabación que definen los SLIs una sola vez**
   (`observability/prometheus/rules/slo.yml`). El dashboard, las alertas y
   cualquier reporte usan exactamente la misma fórmula — no hay riesgo de que
   un panel calcule la disponibilidad distinto que una alarma.

### El dashboard

`observability/grafana/dashboards/slo-dashboard.json`, provisionado
automáticamente. Trece paneles en cinco filas, ordenadas por lo que se mira
primero durante un incidente:

| Fila | Contenido |
|---|---|
| **SLIs** | Disponibilidad, latencia p99, burn rate, error budget restante |
| **Tráfico y latencia** | RPS por status code, percentiles con la línea del SLO |
| **Cache** | Hit rate contra el objetivo de 90%, hits vs misses, fuente de los cálculos |
| **Por endpoint** | Requests y latencia p95 desagregados |
| **Recursos** | Conexiones a la base, antigüedad del último precómputo |

Cada panel lleva una descripción que explica **por qué está ahí**, visible al
pasar el mouse. El panel de hit rate del cache dice explícitamente que es el
número del que depende todo el cálculo de capacidad.

## 7. Distributed tracing

**Estado: hook presente, no activado.** El código tiene `otel_enabled` y
`otel_exporter_otlp_endpoint` en la configuración, y el `trace_id` ya propaga
por toda la request.

**Por qué no lo activé**: con un solo servicio, el tracing distribuido agrega
overhead y costo para responder preguntas que los logs estructurados ya
responden. El `trace_id` correlaciona todo lo que necesito hoy.

**Cuándo lo activaría** — cualquiera de estas tres condiciones:

1. **Un segundo servicio** llama a este. Ahí el valor aparece de inmediato:
   sin tracing no se puede saber si la latencia es propia o del upstream.
2. **La latencia p99 se degrada sin causa clara** en las métricas. El tracing
   muestra el desglose por span dentro de la request.
3. **El precómputo se vuelve un pipeline** con varios pasos.

**Cómo lo activaría**: sidecar de ADOT (AWS Distributed Tracing) en la task,
instrumentación automática de FastAPI y SQLAlchemy, y sampling del 1% más el
100% de los errores — el mismo criterio que uso para los logs.

Prefiero declarar esto explícitamente antes que agregar OpenTelemetry para
poder decir que está.

---

## 8. Dashboard

Un solo dashboard, ordenado por lo que se mira primero durante un incidente:

1. **Cabecera** — SLOs vigentes y link a los runbooks.
2. **Tráfico y errores** — requests, 5xx, 4xx superpuestos. Responde
   *"¿cuánto tráfico hay y cuánto está fallando?"*.
3. **Latencia (SLI)** — p50, p95, p99 con **línea de anotación en el SLO**. Se
   ve de un vistazo si se está violando.
4. **Capacidad** — tasks corriendo, CPU, memoria. Responde *"¿el autoscaling
   está reaccionando?"*.
5. **Base de datos** — CPU, conexiones, latencia de lectura.
6. **Errores recientes** — query de Insights con los últimos 50 ERROR y sus
   `trace_id`, listos para copiar.

El orden no es estético: es la secuencia de diagnóstico. *¿Está roto? → ¿cuán
roto? → ¿tenemos capacidad? → ¿es la base? → ¿qué dice el error?*

---

## 9. Qué falta validar

Este documento describe un sistema diseñado, no medido. Antes de confiar en él:

1. **Provocar cada alarma a propósito** y verificar que dispara. Una alarma
   nunca probada es una alarma que no existe.
2. **Medir el hit rate real** con `cache_operations_total` bajo tráfico
   representativo. Es el supuesto del que depende todo.
3. **Escribir los runbooks.** Las alarmas los referencian por URL, pero el
   contenido está pendiente — ver `OPERATIONS.md` para los esqueletos.
4. **Calibrar los umbrales con datos reales.** Los 300 ms de p99 salen de un
   cálculo de componentes, no de una medición. Si el p99 real es de 40 ms, el
   SLO debería apretarse.
