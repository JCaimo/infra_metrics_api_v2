# Infra Metrics API

API REST que expone información de infraestructura — estado de servicios,
historial de deploys, incidentes y disponibilidad — al resto de la organización.

**Challenge DevOps & Platform Engineering.**

---

## Índice

- [Qué hace](#qué-hace)
- [Levantar en local](#levantar-en-local)
- [Endpoints](#endpoints)
- [Decisiones de diseño](#decisiones-de-diseño)
- [Desplegar](#desplegar)
- [Documentación](#documentación)
- [Estado del proyecto](#estado-del-proyecto)

---

## Qué hace

Responde preguntas que un equipo de infraestructura hace de verdad:

- ¿Cuál es el uptime de `checkout` en los últimos 30 días? ¿Cumple su SLO?
- ¿Qué servicios tienen incidentes abiertos ahora mismo?
- ¿Este incidente empezó justo después de un deploy?

### Modelo de dominio

| Entidad | Escritura | Naturaleza |
|---|---|---|
| **Service** | Manual (admin) | Catálogo, cambia poco |
| **Deployment** | Pipeline de CI/CD | Evento append-only |
| **Incident** | Alerting (Alertmanager/PagerDuty) | Evento con ciclo de vida acotado |
| **AvailabilityWindow** | Job de precómputo | Proyección derivada y reconstruible |

El sistema **se auto-observa**: el propio pipeline de despliegue hace
`POST /deployments` cuando termina un deploy.

---

## Levantar en local

**Requisitos**: Docker y Docker Compose.

```bash
cd api
cp .env.example .env
docker compose up -d --build
```

Levanta Postgres, Redis, corre las migraciones y arranca la API.

**Cargar datos de ejemplo** (90 días de historia sintética):

```bash
docker compose --profile seed up seed
```

**Verificar:**

```bash
curl http://localhost:8000/health/ready | jq

curl -H "X-API-Key: local-reader-key" \
  http://localhost:8000/api/v1/services | jq
```

**Interfaces disponibles:**

| URL | Qué es |
|---|---|
| http://localhost:8000/demo | Página de demostración del dominio |
| http://localhost:8000/docs | Documentación interactiva (OpenAPI) |
| http://localhost:8000/metrics | Telemetría en formato Prometheus |

**Stack de observabilidad** (perfil opcional):

```bash
docker compose --profile observability up -d
```

| URL | Qué es |
|---|---|
| http://localhost:3000 | Grafana con el dashboard de SLOs |
| http://localhost:9090 | Prometheus |

### Comandos útiles

```bash
make up        # levantar todo
make seed      # cargar datos de ejemplo
make logs      # seguir logs de la API
make test      # correr tests con coverage
make lint      # ruff + mypy
make security  # bandit + pip-audit
make clean     # bajar todo y borrar volúmenes
```

### API keys de desarrollo

Definidas en `docker-compose.yml`, **sólo para local**:

| Key | Rol | Permisos |
|---|---|---|
| `local-reader-key` | reader | GET |
| `local-writer-key` | writer | GET + POST/PATCH de eventos |
| `local-admin-key` | admin | Todo |

En AWS las keys se generan con `random_password` y viven en Secrets Manager.
**No hay ninguna credencial en el código.**

---

## Endpoints

### Lectura

```
GET  /api/v1/services                          Catálogo con filtros
GET  /api/v1/services/{id}                     Detalle + último deploy + incidentes abiertos
GET  /api/v1/services/{id}/availability        Uptime sobre un rango, con SLO
GET  /api/v1/services/{id}/timeline            Deploys e incidentes correlacionados
GET  /api/v1/deployments                       Serie temporal, paginación por cursor
GET  /api/v1/incidents                         Serie temporal, paginación por cursor
```

### Escritura

```
POST   /api/v1/deployments      ← lo llama el pipeline de CI/CD
POST   /api/v1/incidents        ← lo llama el sistema de alerting
PATCH  /api/v1/incidents/{id}   ← resolución del incidente
```

Ambos POST aceptan el header `Idempotency-Key`.

### Operacionales

```
GET  /health/live     Liveness — sin dependencias externas
GET  /health/ready    Readiness — verifica DB y cache
GET  /metrics         Telemetría en formato Prometheus
```

### Ejemplos

```bash
# Disponibilidad de un mes cerrado
curl -H "X-API-Key: local-reader-key" \
  "http://localhost:8000/api/v1/services/svc_checkout/availability?from=2026-06-01&to=2026-06-30" | jq

# Timeline: ¿el incidente vino después de un deploy?
curl -H "X-API-Key: local-reader-key" \
  "http://localhost:8000/api/v1/services/svc_checkout/timeline" | jq '.data.events[] | select(.correlated_with != null)'

# Registrar un deploy (lo que hace el CI)
curl -X POST -H "X-API-Key: local-writer-key" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: pipeline-run-123" \
  -d '{"service_id":"svc_checkout","version":"v2.4.1","status":"success","initiated_by":"ci-pipeline","commit_sha":"a3f5c21"}' \
  http://localhost:8000/api/v1/deployments | jq
```

---

## Decisiones de diseño

### REST, no GraphQL

A 10k RPS quiero cachear en el edge y limitar por endpoint. GraphQL manda todo
por POST a una sola ruta, lo que complica ambas cosas, y agrega un vector de
DoS vía queries anidadas. Los consumidores son máquinas con queries
predecibles: el beneficio de GraphQL no aplica.

### Python + FastAPI

FastAPI es ASGI y async nativo, con OpenAPI automático y validación por
Pydantic. **El cuello de botella acá es I/O a la base y el cache, no el
runtime.** Go daría más throughput por pod; el trade-off tomado fue velocidad
de desarrollo y mantenibilidad para un equipo de una persona en una semana.

### Disponibilidad: estrategia híbrida

- **Días cerrados** → precomputados por un job, inmutables, cache de 24 h.
- **Día en curso** → calculado al vuelo desde incidentes, cache de 30 s.

El campo `meta.source` (`precomputed` / `realtime` / `mixed`) e `is_partial`
le dicen al consumidor **si lo que recibió puede cambiar todavía**. Es honestidad
sobre la naturaleza del dato.

No hay razón para recalcular el uptime de marzo en cada request, ni para servir
datos de hoy con 6 horas de retraso.

### Paginación mixta

- **Offset** para el catálogo de servicios: set acotado, saltar páginas es un
  caso de uso real.
- **Cursor (keyset)** para deploys e incidentes: tablas que crecen sin límite,
  donde un `OFFSET 250000` obliga a Postgres a escanear y descartar esas filas.

### Sólo SEV1 y SEV2 descuentan disponibilidad

SEV1 cuenta el 100% del tiempo, SEV2 el 50% (degradación parcial). SEV3 y SEV4
son ruido operativo: no son downtime desde la perspectiva del cliente. Es una
regla de negocio explícita en `models/domain.py`, no una constante escondida.

### Liveness ≠ Readiness

`/health/live` no toca la base. Si lo hiciera, un parpadeo de RDS haría que ECS
matara **todas** las tasks, convirtiendo una degradación en una caída total.
`/health/ready` sí verifica dependencias y es el que mira el ALB: saca la task
de rotación sin matarla.

### Errores RFC 7807

Todas las respuestas de error son `application/problem+json` con un `trace_id`
que correlaciona con los logs. Cuando alguien reporta un problema, ese ID lleva
directo a la request exacta.

### Sin NAT Gateway

Las tasks corren en subnets privadas y llegan a AWS por VPC Endpoints. Cuesta
menos ($110 vs $121/mes) **y** reduce la superficie de exfiltración: las tasks
no tienen salida arbitraria a internet.

---

## Desplegar

Ver **[run.md](run.md)** para el procedimiento completo.

Resumen:

```bash
cd iac/envs/prod
cp terraform.tfvars.example terraform.tfvars
# editar terraform.tfvars: certificate_arn es obligatorio

terraform init
terraform plan
terraform apply
```

El pipeline de CI/CD (`cicd/github-actions/`) hace el resto: build ARM64,
escaneo de vulnerabilidades, push a ECR y deploy blue/green vía CodeDeploy
con rollback automático.

---

## Documentación

| Documento | Contenido |
|---|---|
| **[run.md](run.md)** | Cómo levantar local y cómo desplegar, paso a paso |
| **[docs/DEPLOY.md](docs/DEPLOY.md)** | Deploy del ambiente demo en AWS: ~$0,22/hora |
| **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** | Diagrama y justificación de la arquitectura |
| **[docs/CAPACITY.md](docs/CAPACITY.md)** | Cómo se llega a 10k RPS: cada número con su cálculo |
| **[docs/COST.md](docs/COST.md)** | Costo como variable de diseño; qué decisiones cambió |
| **[docs/OBSERVABILITY.md](docs/OBSERVABILITY.md)** | SLIs, SLOs, estrategia de alertas |
| **[docs/OPERATIONS.md](docs/OPERATIONS.md)** | Runbooks, cambios en prod, multi-ambiente |
| **[prompts.md](prompts.md)** | Uso de IA: qué se aceptó, qué se descartó y por qué |

---

## Estructura

```
api/                    Código fuente
  app/
    api/                Routers HTTP
    core/               Config, DB, cache, seguridad, observabilidad
    models/             Modelo de dominio (SQLAlchemy)
    schemas/            Contratos de la API (Pydantic)
    services/           Lógica de negocio
    jobs/               Job de precómputo
  migrations/           Alembic
  tests/
  Dockerfile            Multi-stage, usuario no-root
  docker-compose.yml

iac/                    Terraform
  envs/
    prod/               Dimensionado para 10k RPS
    demo/               Mismos módulos, escala mínima (~$0,22/h)
  modules/
    network/            VPC, subnets, VPC endpoints
    security/           SGs, KMS, secretos, IAM
    rds/                Postgres Multi-AZ + réplica
    alb/                Load balancer, target groups blue/green, WAF
    ecs/                Cluster, servicio, autoscaling, cache, job
    codedeploy/         Blue/green y rol OIDC para GitHub
    observability/      SLOs, alarmas, dashboard

cicd/github-actions/
  ci.yml                Lint, tests, seguridad, build
  cd.yml                Deploy blue/green con rollback

scripts/
  loadtest.js           k6: mide capacidad real
```

---

## Estado del proyecto

**Honestidad sobre qué está probado y qué no:**

| Componente | Estado |
|---|---|
| Tests automatizados | **78 pasan** (lógica, contratos, errores, paginación, cache) |
| Terraform | **`validate` limpio** en los 7 módulos y el ambiente prod |
| API en local | Verificada endpoint por endpoint con `docker compose` |
| Cache | **Medido**: miss 37,7 ms → hit 2,3 ms (16× más rápido) |
| Latencia | **Medida**: p50 5,16 ms vs 5,2 ms calculados en CAPACITY.md |
| Resiliencia sin cache | Verificada: con Redis caído la API responde 200 |
| Deploy real en AWS | **Pendiente** |
| Load test a 10k RPS | **Pendiente** — requiere el deploy |
| CloudFront delante del ALB | **Implementado** — `iac/modules/cloudfront/` |

Los números de dimensionamiento (tasks, conexiones, costo) son **cálculos
reproducibles** con un ancla medida en latencia. Cada documento indica
explícitamente dónde termina el cálculo y empieza la suposición.

### Bugs encontrados al ejecutar

Ocho, todos corregidos y con test de regresión donde aplica. Los tres más
interesantes:

- **El cache tenía 0% de hit rate.** La clave incluía `now()` con microsegundos,
  así que cada request generaba una entrada nueva. Invalidaba todo `CAPACITY.md`.
- **`is_partial` siempre en `false`.** El día en curso se reportaba como cerrado
  cuando el cliente no mandaba `to`.
- **naive vs aware datetimes** en cinco lugares, incluida la correlación
  deploy↔incidente del timeline.

El detalle está en `prompts.md`.
