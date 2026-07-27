# Arquitectura

## Diagrama

```
                              Internet
                                 │
                    ┌────────────▼────────────┐
                    │      AWS WAF            │  Rate limit por IP
                    │  4 reglas gestionadas   │  SQLi · Bad inputs · Common
                    └────────────┬────────────┘
                                 │
        ┌────────────────────────▼────────────────────────┐
        │         Application Load Balancer               │
        │  :443 producción  ·  :8443 test (blue/green)    │
        │  TLS 1.3  ·  desync_mitigation: strictest       │
        └───┬────────────────────────────────────┬────────┘
            │                                    │
    ┌───────▼────────┐                  ┌────────▼───────┐
    │  TG "blue"     │                  │  TG "green"    │
    │  (producción)  │◄── CodeDeploy ──►│  (candidata)   │
    └───────┬────────┘                  └────────────────┘
            │
╔═══════════▼═══════════════════════════════════════════════════════╗
║                         VPC 10.0.0.0/16                           ║
║                                                                    ║
║  ┌─────────────┬─────────────┬─────────────┐                      ║
║  │    AZ-a     │    AZ-b     │    AZ-c     │   subnets públicas   ║
║  │  (sólo ALB) │  (sólo ALB) │  (sólo ALB) │   10.0.0-2.0/24      ║
║  └─────────────┴─────────────┴─────────────┘                      ║
║                                                                    ║
║  ┌─────────────┬─────────────┬─────────────┐                      ║
║  │  7 tasks    │  7 tasks    │  7 tasks    │   subnets privadas   ║
║  │  Fargate    │  Fargate    │  Fargate    │   10.0.10-12.0/24    ║
║  │  ARM64      │  ARM64      │  ARM64      │                      ║
║  │  1vCPU/2GB  │  1vCPU/2GB  │  1vCPU/2GB  │   SIN salida a       ║
║  └──────┬──────┴──────┬──────┴──────┬──────┘   internet           ║
║         │             │             │                              ║
║         │      ┌──────▼──────┐      │                              ║
║         │      │ ElastiCache │      │   Redis 7                    ║
║         │      │  primary +  │      │   allkeys-lru                ║
║         │      │   réplica   │      │   Multi-AZ failover          ║
║         │      └─────────────┘      │                              ║
║         │                           │                              ║
║  ┌──────▼───────────────────────────▼──────┐                      ║
║  │            subnets de base de datos     │   10.0.20-22.0/24    ║
║  │  ┌──────────────┐   ┌────────────────┐  │                      ║
║  │  │ RDS primary  │   │  read replica  │  │   Postgres 16        ║
║  │  │  Multi-AZ    │──►│   r6g.xlarge   │  │   cifrado con KMS    ║
║  │  │  r6g.xlarge  │   │                │  │                      ║
║  │  └──────▲───────┘   └────────────────┘  │                      ║
║  └─────────┼──────────────────────────────-┘                      ║
║            │                                                       ║
║  ┌─────────┴────────┐        ┌──────────────────────────────┐     ║
║  │ ECS Scheduled    │        │      VPC Endpoints           │     ║
║  │ Task 00:30 UTC   │        │  ECR·Logs·Secrets·SSM·S3     │     ║
║  │ (precómputo)     │        │  (reemplazan al NAT Gateway) │     ║
║  └──────────────────┘        └──────────────────────────────┘     ║
╚════════════════════════════════════════════════════════════════════╝
            │                              │
    ┌───────▼────────┐          ┌──────────▼──────────┐
    │ Secrets Manager│          │  CloudWatch         │
    │  + KMS (rot.)  │          │  Logs · Métricas    │
    └────────────────┘          │  Alarmas · SNS      │
                                └─────────────────────┘
```

### Flujo de una request

```
GET /api/v1/services/svc_checkout/availability?from=2026-05-01&to=2026-05-31

 1. WAF          → ¿rate limit por IP? ¿patrón malicioso?
 2. ALB          → termina TLS, elige una task sana (round robin)
 3. Middleware   → asigna trace_id, arranca el cronómetro
 4. Rate limit   → sliding window en Redis, por API key
 5. Auth         → X-API-Key → rol (comparación en tiempo constante)
 6. Cache        → hit (90%) → responde en ~3 ms   ────────────┐
                   miss ↓                                       │
 7. Réplica      → ventanas cerradas desde availability_windows │
 8. Cálculo      → día en curso al vuelo desde incidents        │
 9. Cache SET    → TTL 24h si todo cerrado, 30s si hay parcial  │
10. gzip         → si la respuesta supera 1 KB                  │
11. Log          → sampleado al 10%; errores y lentas siempre ◄─┘
```

---

## Las decisiones que importan

### 1. El perfil de carga define la arquitectura

Antes de elegir tecnología: **¿qué tipo de tráfico es?**

| | Volumen | Naturaleza |
|---|---|---|
| Lecturas | ~99% | Datos mayormente inmutables |
| Escrituras | Decenas/día | Eventos desde CI/CD y alerting |

**Los 10k RPS son de lectura.** Consecuencias directas:

- **No hace falta una cola** delante de las escrituras. Decenas de writes
  diarios van al primary sin ninguna presión. Meter Kinesis o SQS acá sería
  resolver un problema que no tengo.
- El trabajo real es servir lecturas de datos que casi nunca cambian → **cache
  agresivo y réplica de lectura**.
- La base se dimensiona para ~1.000 RPS (el 10% que no pega en cache), no para
  10.000.

> Si el perfil cambiara — por ejemplo, ingerir métricas crudas cada 15 s — la
> arquitectura correcta sería otra: cola delante del writer y una time-series
> DB. **No es este caso.**

### 2. Cache por naturaleza del dato, no por endpoint

El TTL no es una constante global; sale de **cuánto puede cambiar cada dato**:

| Dato | TTL | Por qué |
|---|---|---|
| Ventanas cerradas | 24 h | Inmutables. El uptime de marzo no cambia. |
| Ventana en curso | 30 s | Cambia, pero tolera 30 s de retraso. |
| Catálogo de servicios | 5 min | Cambia con altas/bajas: semanas. |
| Series de eventos | sin cache | Filtros arbitrarios; poco valor. |

Y el consumidor **se entera de qué recibió**:

```json
"meta": { "source": "mixed", "is_partial": true, "computed_at": "..." }
```

`source` puede ser `precomputed`, `realtime` o `mixed`. `is_partial` avisa que
algún período todavía puede cambiar. Es honestidad sobre la naturaleza del dato:
un cliente que ve `is_partial: true` sabe que no debe guardar ese número como
definitivo.

### 3. Precómputo híbrido, sin orquestador

- **Días cerrados** → job que corre a las 00:30 UTC, UPSERT idempotente.
- **Día en curso** → cálculo al vuelo desde `incidents`.

**Lo que deliberadamente NO hice**: Airflow, Step Functions, EventBridge con
Lambdas encadenadas. Es un UPSERT sobre unos pocos miles de filas. Una ECS
Scheduled Task alcanza. Si sobre-ingenierizara esto, la pregunta en la defensa
pasaría a ser *"¿por qué tanta infraestructura para esto?"* — y sería una
buena pregunta.

El job recalcula **los últimos 3 días**, no sólo ayer: un incidente puede
resolverse tarde o corregirse retroactivamente.

**Si el job falla**, la API sigue respondiendo (calcula todo al vuelo), sólo
que más lento y con más carga en la base. Es degradación, no caída. Hay una
alarma dedicada porque un fallo silencioso acumula días sin precomputar.

### 4. Sin NAT Gateway

Las tasks están en subnets privadas **sin ruta a 0.0.0.0/0**. Llegan a AWS por
VPC Endpoints: ECR, Logs, Secrets Manager, SSM (Interface) y S3 (Gateway,
gratis).

| | Costo/mes | Superficie |
|---|---:|---|
| 3 NAT Gateway + tráfico | $121 | Salida arbitraria a internet |
| **5 endpoints × 3 AZ** | **$110** | **Sólo servicios de AWS** |

M�s barato **y** más seguro. Si en el futuro hiciera falta llamar a una API
externa, se agrega el NAT en ese momento.

> El endpoint de **S3 es obligatorio** aunque no parezca: ECR guarda las capas
> de imagen en S3. Sin él, el pull falla aunque estén los endpoints de ECR.

### 4b. CloudFront delante del ALB — sin duplicar el WAF

El cálculo de costo (`COST.md`) mostró algo contraintuitivo: el WAF cuesta
23 veces más que todo el cómputo junto, porque cobra por request
inspeccionada. Con 10k RPS eso son ~$15.768/mes.

CloudFront resuelve esto absorbiendo tráfico en el edge **antes** de que
llegue al WAF — no reemplazando al WAF, sino reduciendo cuánto tráfico lo
toca.

**La decisión clave: el WAF no se mueve a CloudFront.** Un WAF con scope
`CLOUDFRONT` tiene que crearse en `us-east-1` sin importar en qué región
esté el resto de la infraestructura — eso exige un segundo provider
aliased y, peor, un segundo WAF (cobrando dos veces: una vez en el ALB, otra
en CloudFront). En cambio, el WAF se queda exactamente donde estaba, en el
ALB, y CloudFront simplemente le manda menos tráfico. Mismo ahorro
($15.768 → ~$6.307, con 60% de aciertos de cache en el edge), la mitad de
la complejidad.

**Qué se cachea y qué no.** Solo dos rutas de lectura —`/availability` y
`/timeline`— con un TTL fijo de 60 segundos. Todo lo demás (escrituras,
health checks, métricas, la página de demo) no se cachea, por defecto: la
opción segura es no cachear algo que no debería, no al revés.

**Un detalle de seguridad que casi se pasa por alto:** la API key va
incluida en la clave de cache de CloudFront. Sin esto, una respuesta
cacheada con una key válida podría servirse a un cliente con una key
inválida o sin key — el acierto de cache nunca pasa por el origen, así que
nunca se vuelve a autenticar. Con la key en la clave, un cliente distinto
simplemente no encuentra nada en cache y sigue de largo hasta el origen,
donde sí se valida.

**Y el security group del ALB ahora solo acepta tráfico desde los edge
locations de CloudFront** (vía el prefix list administrado por AWS
`com.amazonaws.global.cloudfront.origin-facing`), no desde cualquier IP.
Alguien que intente saltarse el cache pegándole directo al balanceador ya
ni siquiera llega a la capa de aplicación.

**Sin dominio propio, sin problema.** CloudFront tiene su propio
certificado por defecto (`*.cloudfront.net`), así que el cliente final
sigue viendo HTTPS aunque el ALB de origen no tenga certificado — el tramo
público es el que importa, y ese lo cubre CloudFront solo.

### 5. RDS sobre Aurora

Aurora falla sobre más rápido (~30 s vs ~90 s) y escala mejor, pero cuesta
aproximadamente el doble.

Con >90% de hit rate, la carga real que llega a la base son ~1.000 RPS de
queries indexadas. **RDS Multi-AZ con una réplica alcanza.** La migración a
Aurora después no requiere cambiar la aplicación: es el mismo protocolo.

`db.r6g.xlarge` está elegida **por `max_connections` (3.604), no por CPU** —
ver `CAPACITY.md`. Es un trade-off explícito: pago memoria para escalar
horizontalmente sin agregar PgBouncer.

### 6. Liveness ≠ Readiness

| Endpoint | Chequea | Quién lo usa | Si falla |
|---|---|---|---|
| `/health/live` | Nada externo | ECS | **Mata la task** |
| `/health/ready` | DB (crítica), cache (no crítica) | ALB | Saca de rotación |

Si `/health/live` chequeara la base, un parpadeo de RDS haría que ECS matara
**todas** las tasks simultáneamente — convirtiendo una degradación transitoria
en una caída total con arranque en frío.

El cache es una dependencia **no crítica**: sin Redis la app responde más
lento, no falla. `readiness` lo reporta como `degraded`, no como `down`.

### 7. Blue/green por el rollback, no por el downtime

Un rolling update también despliega sin downtime. El valor real de blue/green
es **la velocidad de vuelta atrás**.

Con `termination_wait_minutes = 15`, la versión anterior sigue viva y
registrada 15 minutos después del switch. Revertir es **re-apuntar el listener
del ALB**: segundos. Con rolling habría que redesplegar la imagen anterior:
varios minutos con el servicio degradado.

El costo es capacidad doble durante esa ventana. **Vale la pena.**

Tres alarmas conectadas a CodeDeploy abortan y revierten automáticamente si se
disparan durante el deploy: error budget fast burn, latencia p99 y healthy
targets. Eso es lo que responde al *"no quiero sorpresas a las 3am"*.

### 8. Seguridad por defecto

**Cadena de security groups.** Cada eslabón referencia al SG anterior, nunca un
CIDR abierto:

```
internet → ALB(:443) → ECS(:8000) → RDS(:5432)
                    └→ ElastiCache(:6379)
```

**Secretos.** Ninguna credencial en el código, el repositorio o la task
definition en texto plano. La contraseña de la base la genera Terraform con
`random_password`; las API keys viven en Secrets Manager con `ignore_changes`
para que la rotación no la pise Terraform. La task definition las referencia
por ARN en el campo `secrets`, y el entrypoint arma la `DATABASE_URL` en runtime.

**IAM con dos roles separados:**
- *Execution role* — lo usa el agente de ECS (pull de imagen, resolver
  secretos). Restringido a **dos ARNs específicos**, no `"*"`.
- *Task role* — lo usa el código. Deliberadamente casi vacío: la app no
  necesita llamar a ninguna API de AWS. Sólo tiene ECS Exec, para debug
  auditado por CloudTrail sin bastion ni claves SSH.

**Pipeline sin claves.** GitHub Actions se autentica por OIDC. El rol sólo
puede asumirse desde este repositorio y desde refs declaradas.

### 9. Defensa en capas contra abuso

| Capa | Dónde | Qué hace |
|---|---|---|
| 1 | WAF | Rate limit por IP, patrones maliciosos |
| 2 | App | Rate limit por **API key**, distinto para lectura y escritura |
| 3 | App | Cap de rango temporal y de datapoints |

La capa 2 usa **fail-open**: si Redis no responde, deja pasar. A 10k RPS un
fail-closed convertiría una caída de cache en una caída total de la API.

La capa 3 es la que protege la base: un `?from=2015-01-01` no puede tumbar
Postgres, y un rango grande **degrada la granularidad** en vez de rechazar.

---

## Cómo se cumple cada requisito

| Requisito | Cómo |
|---|---|
| **Exposición pública segura** | WAF → ALB con TLS 1.3 → tasks privadas sin salida a internet |
| **Alta disponibilidad** | 3 AZs, 21 tasks (7 por AZ), RDS Multi-AZ, cache con failover |
| **Escalabilidad 10k RPS** | Cache 90% + autoscaling 21→63 tasks + réplica de lectura. Cálculo en `CAPACITY.md` |
| **Tolerancia a fallos** | Perder 1 AZ deja 14 tasks = 14k RPS. Circuit breaker en deploys. Degradación sin cache |
| **Manejo de secretos** | Secrets Manager + KMS con rotación. Nada en el código |
| **Monitoreo** | SLI/SLO con burn rate, dashboard, alarmas por severidad, `/metrics` Prometheus |
| **Autoscaling** | Target tracking por requests/target + respaldo por CPU |
| **WAF / rate limiting** | WAF con 4 reglas + rate limit por key en la app |
| **Blue/green** | CodeDeploy canary 10%/5min con rollback automático por alarma |
| **Observabilidad** | Ver `OBSERVABILITY.md` |
| **Tests** | Lógica de negocio, contratos, errores, sampling |

---

## Lo que dejé afuera y por qué

| Decisión | Motivo |
|---|---|
| **PgBouncer / RDS Proxy** | Ahorraría ~$554/mes y permitiría bajar a `r6g.large`. Agrega un componente que operar; a esta escala no se justifica todavía |
| **OpenTelemetry / X-Ray** | El código tiene el hook (`otel_enabled`), pero con un solo servicio el distributed tracing aporta poco. Con 3+ servicios sería prioritario |
| **Multi-región** | El SLO de 99.9% se cumple con Multi-AZ. Multi-región es para 99.99%, y multiplica costo y complejidad |
| **Fargate Spot** | Soportado (`fargate_spot_weight`) pero en 0. Ahorra $242/mes (2,4%) a cambio de perder capacidad con 2 min de aviso durante un pico |
| **Unión de intervalos en downtime** | Incidentes simultáneos suman por separado. Es una simplificación consciente, documentada en el código |
