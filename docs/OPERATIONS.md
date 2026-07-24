# Operaciones

Cubre las preguntas abiertas del challenge: **estrategia multi-ambiente** y
**governance de cambios en producción**. Más los runbooks que las alarmas
referencian.

---

## 1. Estrategia multi-ambiente

> *¿Cómo garantizás paridad staging/prod sin procesar datos sensibles en
> staging?*

### El mismo código, distintos parámetros

Los módulos de Terraform son **idénticos** entre ambientes. Lo único que cambia
es el archivo de variables:

```
iac/
  modules/          ← compartidos, sin condicionales por ambiente
  envs/
    prod/terraform.tfvars
    staging/terraform.tfvars     ← mismos módulos, otros valores
```

**Regla dura: ningún `count = var.environment == "prod" ? 1 : 0` en los
módulos.** En cuanto un módulo se comporta distinto según el ambiente, staging
deja de probar lo que va a producción y la paridad se vuelve teatro.

Lo que sí cambia son valores dimensionales:

| Variable | staging | prod | Por qué |
|---|---|---|---|
| `min_capacity` | 2 | 21 | Staging no recibe 10k RPS |
| `max_capacity` | 6 | 63 | |
| `db_instance_class` | db.t4g.medium | db.r6g.xlarge | Costo |
| `db_read_replica_count` | 0 | 1 | La app funciona igual sin réplica |
| `multi_az` | false | true | |
| `deletion_protection` | false | true | Staging debe poder destruirse |
| `waf_enabled` | true | true | **Igual**: si no, no se prueba el WAF |
| `deployment_controller` | CODE_DEPLOY | CODE_DEPLOY | **Igual**: el deploy se prueba en staging |

Lo estructural — topología de red, cadena de security groups, roles de IAM,
health checks, estrategia de deploy — **es idéntico**. Un bug de configuración
en un security group aparece en staging.

> **Costo de staging**: ~$180/mes con esta configuración, contra ~$5.400 de
> producción. La paridad estructural cuesta poco; la paridad de escala sería
> carísima y no aporta.

### Datos: sintéticos, no anonimizados

**Staging nunca recibe una copia de la base de producción.** Ni siquiera
anonimizada.

Anonimizar es un problema difícil que se hace mal: quedan campos de texto libre
con datos identificatorios, la re-identificación por cruce es real, y el proceso
hay que auditarlo cada vez que se agrega una columna. Es un riesgo de
cumplimiento permanente a cambio de datos que igual no son representativos.

**En su lugar**: el mismo generador que uso en local (`scripts/seed.py`), con
volumen mayor.

```bash
# staging: 2 años de historia, 200 servicios
python -m scripts.seed --services 200 --days 730
python -m app.jobs.precompute --from 2024-07-01 --to 2026-07-21
```

| | Datos reales anonimizados | Datos sintéticos |
|---|---|---|
| Riesgo de fuga | Real | **Cero** |
| Cumplimiento | Auditoría permanente | **No aplica** |
| Volumen | Fijo al de producción | **Ajustable** |
| Casos borde | Los que ocurrieron | **Los que yo quiera** |
| Reproducibilidad | Cambia con cada refresh | **`random.seed(42)`** |

La última fila importa más de lo que parece: un bug reproducible en staging se
reproduce igual la semana que viene.

**Lo que este enfoque no cubre**: distribuciones raras de datos reales — un
servicio con 50.000 incidentes, o timestamps con timezone inconsistente por una
migración vieja. Para eso hay que **enriquecer el generador cuando aparece un
bug en producción**: cada incidente que revela un caso borde se convierte en un
caso del seed. Así staging mejora con el tiempo en vez de degradarse.

### Cómo se verifica la paridad

```bash
# Los planes de ambos ambientes deben diferir SÓLO en valores dimensionales
cd iac/envs/staging && terraform plan -out=stg.plan
cd ../prod && terraform plan -out=prd.plan
terraform show -json stg.plan | jq -S '.resource_changes[].type' > /tmp/stg-types
terraform show -json prd.plan | jq -S '.resource_changes[].type' > /tmp/prd-types
diff /tmp/stg-types /tmp/prd-types   # debe estar vacío
```

Si aparecen tipos de recurso distintos, la paridad se rompió y hay que
justificarlo o arreglarlo.

### Promoción de artefactos

**La misma imagen que se validó en staging es la que va a producción.** No se
reconstruye:

```
main → build (sha-a1b2c3) → ECR
                              ├→ deploy staging  → smoke tests → soak 24h
                              └→ deploy prod     ← el MISMO tag
```

Reconstruir para producción invalida todo lo que se probó: distinta versión de
una dependencia transitiva, distinto orden de capas, distinto binario.

---

## 2. Governance de cambios en producción

> *¿Cómo gestionarías un cambio crítico en prod fuera de horario?*

### Clasificación por riesgo

**La velocidad de respuesta depende de qué tan reversible es el cambio**, no de
qué tan urgente parece.

| Tipo | Ejemplo | Aprobación | Rollback |
|---|---|---|---|
| **Rutinario** | Bugfix, config sin esquema | Pipeline + 1 review | Automático (segundos) |
| **Riesgoso** | Migración destructiva, cambio de IAM | 2 reviewers + ventana | Manual (minutos) |
| **Emergencia** | Mitigar un incidente activo | Break-glass | **Puede no haber** |

### Cambio rutinario fuera de horario

**Se puede.** El sistema está diseñado para eso: canary 10%/5min, alarmas
conectadas a CodeDeploy que revierten solo, smoke tests automáticos, y la
versión anterior viva 15 minutos.

La pregunta correcta no es *"¿es tarde?"* sino **"¿cuánto error budget queda?"**:

- Budget sano → adelante, el rollback automático cubre el riesgo.
- Budget consumido → esperar, salvo que el cambio *sea* la mitigación.

### Cambio riesgoso fuera de horario

**Regla: no, salvo que sea la mitigación de un incidente activo.**

La razón no es burocrática. Un cambio riesgoso a las 3am tiene menos gente
disponible para revisar, tiempos de reacción peores, y el que lo hace está
cansado. El costo esperado de esperar 6 horas casi siempre es menor que el de
equivocarse.

Si igual hay que hacerlo:

1. **Segunda persona en la llamada.** No revisión asíncrona: alguien mirando en
   vivo.
2. **Plan de rollback escrito antes de empezar**, y probado en staging.
3. **Snapshot de RDS verificado** (`available`, no `creating`).
4. **`wait_for_approval = true`** en CodeDeploy: el tráfico no se desvía hasta
   aprobación manual, tras validar contra el listener de test.
5. **Un solo cambio.** Nunca combinar migración con cambio de código en la
   misma ventana: si algo falla, no se sabe cuál fue.

### Break-glass

Para mitigar un incidente activo, esperar aprobaciones causa más daño que el
cambio.

```bash
# Deploy de emergencia: saltea el gate de aprobación
gh workflow run cd.yml \
  -f image_tag=sha-<hotfix> \
  -f environment=production \
  -f skip_migrations=true
```

**Condiciones no negociables del break-glass:**

1. **Declarar el incidente primero.** El `POST /incidents` va antes que el
   deploy — el sistema registra su propio incidente.
2. **Anunciarlo en el canal de guardia** antes de ejecutar.
3. **Postmortem dentro de las 48 horas**, sin excepción.
4. **Todo queda auditado**: CloudTrail registra el `AssumeRoleWithWebIdentity`,
   GitHub el actor y el input, CodeDeploy la revisión exacta.

El break-glass no elude la auditoría: elude **la espera**.

### Migraciones: expand/contract

Durante un blue/green conviven dos versiones del código contra **el mismo
esquema**. Una migración destructiva rompe la versión vieja mientras el deploy
está en curso.

Toda migración es **aditiva**. Un cambio destructivo se parte en dos releases:

```
Release N     — expand
  · agregar columna nullable / tabla / índice CONCURRENTLY
  · el código nuevo escribe en ambos lugares, lee del viejo

Release N+1   — migrate
  · backfill de datos
  · el código lee del nuevo

Release N+2   — contract
  · borrar la columna vieja (ninguna versión viva la usa)
```

Es más lento y vale la pena: **cada paso es reversible por separado.**

El pipeline verifica que el downgrade funcione (`alembic downgrade base &&
alembic upgrade head`) y detecta drift entre modelos y migraciones
(`alembic check`). Un downgrade que nunca se probó no es un plan de rollback.

---

## 3. Runbooks

Las alarmas apuntan a estas URLs. Estos son los esqueletos; el contenido real
se completa con incidentes reales.

### `error-budget-fast-burn`

**Síntoma**: >1,44% de 5xx durante 10 minutos. A 10k RPS son ~144 errores/seg.

```bash
# 1. ¿Hubo un deploy reciente? Es la causa más probable.
aws deploy list-deployments --application-name inframetrics-prod \
  --include-only-statuses Succeeded --max-items 3

# 2. ¿Qué error es? Agrupar por tipo.
aws logs start-query --log-group-name /ecs/inframetrics-prod/app \
  --start-time $(date -d '15 min ago' +%s) --end-time $(date +%s) \
  --query-string 'fields exception | filter level="ERROR" | stats count() by exception'

# 3. ¿Es la base?
aws cloudwatch get-metric-statistics --namespace AWS/RDS \
  --metric-name DatabaseConnections --statistics Maximum \
  --dimensions Name=DBInstanceIdentifier,Value=<id> \
  --start-time $(date -u -d '30 min ago' +%FT%TZ) \
  --end-time $(date -u +%FT%TZ) --period 60
```

**Decisión**: si hubo deploy en los últimos 30 min → **rollback primero,
diagnosticar después**. Restaurar el servicio precede a entender la causa.

### `high-latency`

**Síntoma**: p99 >300 ms durante 15 minutos.

Causas en orden de probabilidad:

1. **Cache frío o caído** → revisar `cache_operations_total{result="hit"}`. Un
   hit rate por debajo de 70% explica todo.
2. **Réplica saturada o con lag** → `ReplicaLag` y CPU de la réplica.
3. **Query sin índice introducida en un deploy** → `pg_stat_statements` ordenado
   por `total_exec_time`.
4. **Autoscaling en el techo** → `RunningTaskCount` vs `max_capacity`.

**Mitigación rápida**: subir `min_capacity`. Trata el síntoma mientras se
diagnostica.

### `no-healthy-targets`

**Síntoma**: cero targets sanos. **La API está caída.**

```bash
# ¿Las tasks arrancan y mueren?
aws ecs describe-services --cluster inframetrics-prod --services inframetrics-prod \
  --query 'services[0].events[:10]'

# ¿Por qué se detuvieron?
aws ecs list-tasks --cluster inframetrics-prod --desired-status STOPPED
aws ecs describe-tasks --cluster inframetrics-prod --tasks <arn> \
  --query 'tasks[0].{reason:stoppedReason,exit:containers[0].exitCode}'
```

Causas típicas: readiness falla porque la base no responde; la imagen no existe
o es de arquitectura equivocada (**amd64 en Graviton**); un secreto no se puede
resolver.

### `db-connections`

**Síntoma**: >80% de `max_connections`.

```bash
# Mitigación inmediata: reducir tasks
aws ecs update-service --cluster inframetrics-prod \
  --service inframetrics-prod --desired-count 12
```

Verificar contra `CAPACITY.md`: `tasks × workers × (pool + overflow)` debe
quedar bajo el 80% de 3.604. Si el autoscaling llegó al máximo, el techo está
mal calculado o hay una fuga de conexiones.

### `precompute-failed`

**Síntoma**: el job registró errores. **La API sigue funcionando** — calcula
todo al vuelo, más lento.

```bash
aws logs tail /ecs/inframetrics-prod/precompute --since 24h --filter-pattern ERROR

# Re-ejecutar manualmente (es idempotente: UPSERT)
aws ecs run-task --cluster inframetrics-prod \
  --task-definition inframetrics-prod-precompute --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[...],securityGroups=[...],assignPublicIp=DISABLED}"
```

Si estuvo fallando varios días, correr un backfill:
`python -m app.jobs.precompute --from 2026-07-01 --to 2026-07-20`

---

## 4. Acceso a producción

**No hay bastion host ni claves SSH.** Para debug se usa ECS Exec:

```bash
aws ecs execute-command --cluster inframetrics-prod \
  --task <task-id> --container api --interactive --command "/bin/sh"
```

Cada sesión queda registrada en CloudTrail y su output en el log group
`/ecs/inframetrics-prod/exec`, cifrado con KMS.

El **task role está casi vacío a propósito**: sólo tiene los permisos de ECS
Exec. Si alguien compromete el contenedor, no obtiene acceso a ninguna API de
AWS. Los secretos los resuelve el *execution role* al arrancar la task, no el
código en runtime.

### Rotación de secretos

Las API keys viven en Secrets Manager con `ignore_changes = [secret_string]`:
Terraform las crea pero **no las pisa** en cada apply.

Rotar sin downtime:

1. Agregar la key nueva al secreto, manteniendo la vieja.
2. Reiniciar el servicio (`--force-new-deployment`).
3. Migrar los consumidores.
4. Quitar la vieja y reiniciar.

El formato `key:role,key:role` soporta múltiples keys activas simultáneamente,
que es lo que hace posible la rotación solapada.
