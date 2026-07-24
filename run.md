# run.md — Cómo levantar y desplegar

Dos partes: **local** (5 minutos) y **AWS** (~35 minutos la primera vez).

---

## Parte 1 — Local

### Requisitos

- Docker 24+ y Docker Compose v2
- 4 GB de RAM libres

### Levantar

```bash
git clone <repo> && cd <repo>/api
cp .env.example .env
docker compose up -d --build
```

Esto arranca cuatro cosas en orden:

1. **Postgres 16** y **Redis 7**, ambos con healthcheck
2. **`migrate`** — corre `alembic upgrade head` y termina
3. **`api`** — arranca sólo cuando `migrate` salió con código 0

El orden importa: la API nunca arranca contra un esquema desactualizado.

```bash
docker compose ps          # las 3 deben estar healthy o completed
docker compose logs -f api
```

### Cargar datos de ejemplo

Sin datos la API funciona, pero los endpoints devuelven listas vacías.

```bash
docker compose --profile seed up seed
```

Genera 90 días de historia: 8 servicios, ~500 deploys, ~90 incidentes (40% de
ellos correlacionados con un deploy previo, para que `/timeline` tenga algo
real que mostrar) y después corre el precómputo de ventanas.

El seed usa `random.seed(42)`: **los números son siempre los mismos**, así que
una demo se puede repetir sin sorpresas.

### Verificar

```bash
# 1. Readiness — debe reportar database y cache en ok
curl -s localhost:8000/health/ready | jq

# 2. Catálogo
curl -s -H "X-API-Key: local-reader-key" \
  localhost:8000/api/v1/services | jq '.data[] | {id, tier, current_status}'

# 3. Disponibilidad de un mes cerrado — fijate en meta.source
curl -s -H "X-API-Key: local-reader-key" \
  "localhost:8000/api/v1/services/svc_checkout/availability?from=2026-05-01&to=2026-05-31" \
  | jq '{uptime: .data.uptime_percentage, slo: .data.slo_status, meta}'

# 4. Timeline con correlación deploy → incidente
curl -s -H "X-API-Key: local-reader-key" \
  localhost:8000/api/v1/services/svc_checkout/timeline \
  | jq '.data.events[] | select(.correlated_with != null)'

# 5. Contrato de errores (RFC 7807)
curl -s -H "X-API-Key: local-reader-key" \
  localhost:8000/api/v1/services/svc_no_existe | jq

# 6. Auth: sin key debe dar 401
curl -s -o /dev/null -w "%{http_code}\n" localhost:8000/api/v1/services
```

Docs interactivos: **http://localhost:8000/docs**

### Desarrollo sin Docker

```bash
cd api
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

docker compose up -d db cache      # sólo las dependencias

export DATABASE_URL="postgresql+asyncpg://infra:infra@localhost:5432/infra_metrics"
export REDIS_URL="redis://localhost:6379/0"
export AUTH_ENABLED=false

alembic upgrade head
python -m scripts.seed
python -m app.jobs.precompute --days 90

uvicorn app.main:app --reload
```

### Tests

```bash
make test                              # con coverage
pytest tests/test_availability_logic.py -v    # sólo la lógica de cálculo
```

Los tests usan SQLite in-memory y no necesitan Docker. **Trade-off consciente**:
SQLite no soporta JSONB ni `ON CONFLICT` de Postgres, así que la lógica de
negocio pura (cálculo de downtime, SLO, granularidad, cursores) se testea sin
base de datos, que es donde está el riesgo real de error. El pipeline de CI sí
corre contra Postgres real.

### Problemas comunes

| Síntoma | Causa | Solución |
|---|---|---|
| `api` reinicia en loop | `migrate` falló | `docker compose logs migrate` |
| `readiness` devuelve 503 | Postgres todavía arrancando | Esperar ~10 s |
| `cache: degraded` | Redis caído | **No es un error**: la app degrada a propósito |
| Listas vacías | Falta el seed | `docker compose --profile seed up seed` |
| `availability` con `source: realtime` | Falta el precómputo | Está incluido en el seed |

---

## Parte 2 — Desplegar en AWS

### Requisitos previos

1. **AWS CLI** configurado con permisos de administrador
2. **Terraform ≥ 1.6**
3. **Un certificado en ACM** validado, en la misma región

```bash
# Si no tenés certificado:
aws acm request-certificate \
  --domain-name api.tu-dominio.com \
  --validation-method DNS \
  --region us-east-1
# Validar el CNAME antes de continuar. Sin esto el ALB no levanta.
```

4. **Un billing alarm.** Antes de crear nada:

```bash
aws budgets create-budget --account-id $(aws sts get-caller-identity --query Account --output text) \
  --budget '{"BudgetName":"inframetrics-challenge","BudgetLimit":{"Amount":"50","Unit":"USD"},"TimeUnit":"MONTHLY","BudgetType":"COST"}'
```

### Paso 1 — State remoto (recomendado)

Sin backend remoto, dos `apply` concurrentes corrompen el state.

```bash
aws s3 mb s3://TU-ORG-terraform-state --region us-east-1
aws s3api put-bucket-versioning --bucket TU-ORG-terraform-state \
  --versioning-configuration Status=Enabled

aws dynamodb create-table --table-name terraform-locks \
  --attribute-definitions AttributeName=LockID,AttributeType=S \
  --key-schema AttributeName=LockID,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST
```

Después descomentar el bloque `backend "s3"` en `iac/envs/prod/main.tf`.

### Paso 2 — Configurar

```bash
cd iac/envs/prod
cp terraform.tfvars.example terraform.tfvars
```

Editar `terraform.tfvars`. **Lo único obligatorio es `certificate_arn`.**

> **Para un ambiente descartable** (challenge, demo), poner:
> ```hcl
> deletion_protection = false
> ```
> Sin esto, `terraform destroy` falla en RDS y el ALB, y quedan recursos
> facturando.

### Paso 3 — Aplicar

```bash
terraform init
terraform plan -out=tfplan     # revisar: ~90 recursos
terraform apply tfplan
```

**Tarda 20-25 minutos.** RDS Multi-AZ es lo más lento (~15 min).

El servicio de ECS va a quedar **sin tasks sanas** hasta que exista una imagen
en ECR. Es esperado: la infraestructura se crea primero, la aplicación después.

```bash
terraform output
terraform output -raw github_deploy_role_arn    # para el secret de GitHub
```

### Paso 4 — Primera imagen

El pipeline hace esto solo, pero para el primer deploy manual:

```bash
ECR=$(terraform output -raw ecr_repository_url)
REGION=us-east-1

aws ecr get-login-password --region $REGION \
  | docker login --username AWS --password-stdin ${ECR%%/*}

cd ../../../api
docker buildx build --platform linux/arm64 \
  -t $ECR:sha-$(git rev-parse --short=12 HEAD) --push .
```

> **`--platform linux/arm64` no es opcional.** Las tasks corren en Graviton
> (`cpu_architecture = "ARM64"`). Una imagen amd64 falla al arrancar con un
> error de exec format que no es obvio.

### Paso 5 — Migraciones

Se corren **dentro de la VPC**, con el mismo rol y secretos que la app. La base
no está expuesta a internet.

```bash
cd ../iac/envs/prod
CLUSTER=$(terraform output -raw ecs_cluster_name)
SUBNETS=$(aws ec2 describe-subnets --filters "Name=tag:Name,Values=inframetrics-prod-private-*" \
  --query 'Subnets[].SubnetId' --output text | tr '\t' ',')
SG=$(aws ec2 describe-security-groups --filters "Name=tag:Name,Values=inframetrics-prod-ecs-sg" \
  --query 'SecurityGroups[0].GroupId' --output text)

aws ecs run-task --cluster $CLUSTER \
  --task-definition $(terraform output -raw task_definition_family) \
  --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SG],assignPublicIp=DISABLED}" \
  --overrides '{"containerOverrides":[{"name":"api","command":["export DATABASE_URL=\"postgresql+asyncpg://$DB_USER:$DB_PASSWORD@$DB_HOST:5432/$DB_NAME\" && exec alembic upgrade head"]}]}'
```

### Paso 6 — Desplegar la aplicación

```bash
aws ecs update-service --cluster $CLUSTER \
  --service $(terraform output -raw ecs_service_name) \
  --force-new-deployment

aws ecs wait services-stable --cluster $CLUSTER \
  --services $(terraform output -raw ecs_service_name)
```

### Paso 7 — Verificar

```bash
API_URL=$(terraform output -raw api_url)

curl -s $API_URL/health/ready | jq

# Obtener una API key real desde Secrets Manager
KEY=$(aws secretsmanager get-secret-value \
  --secret-id $(terraform output -raw api_keys_secret_arn) \
  --query SecretString --output text | tr ',' '\n' | grep ':reader$' | cut -d: -f1)

curl -s -H "X-API-Key: $KEY" $API_URL/api/v1/services | jq
```

Dashboard: `terraform output -raw dashboard_url`

---

## Parte 3 — Pipeline de CI/CD

### Configurar GitHub

```bash
gh secret set AWS_DEPLOY_ROLE_ARN --body "$(terraform output -raw github_deploy_role_arn)"
gh secret set AWS_CI_ROLE_ARN --body "$(terraform output -raw github_deploy_role_arn)"
```

**No hay claves de acceso de AWS almacenadas en GitHub.** La autenticación es
OIDC: el rol sólo puede ser asumido desde este repositorio y desde las refs
declaradas en `github_allowed_refs`.

Ajustar `github_repository` en `terraform.tfvars` con tu `org/repo` real, y
crear los *environments* `staging` y `production` en GitHub con reviewers
requeridos si querés gate de aprobación manual.

### Flujo

```
push a main
  └─> ci.yml
        ├── lint (ruff, mypy)
        ├── test (Postgres + Redis reales, alembic check, downgrade probado)
        ├── security (bandit, pip-audit, gitleaks, checkov)
        ├── terraform (fmt, validate, tflint)
        └── build → ECR (ARM64, tag sha-XXXX, escaneo Trivy)
              └─> cd.yml
                    ├── preflight (¿existe la imagen? ¿tiene CVEs críticos?)
                    ├── migrate (snapshot RDS + alembic dentro de la VPC)
                    ├── deploy (CodeDeploy blue/green, canary 10%/5min)
                    ├── smoke-test (6 verificaciones + 3 min de métricas)
                    └── rollback (automático si algo falla)
```

### Deploy manual

```bash
gh workflow run cd.yml \
  -f image_tag=sha-a1b2c3d4e5f6 \
  -f environment=production
```

### Rollback

**Tres niveles, de más rápido a más lento:**

1. **Automático durante el deploy** (segundos). CodeDeploy vigila tres alarmas:
   error budget fast burn, latencia p99 y healthy targets. Si alguna se dispara
   durante la ventana, revierte solo.

2. **Automático post-deploy** (~2 min). Si los smoke tests fallan después del
   switch, el job `rollback` de `cd.yml` re-apunta el listener a la revisión
   anterior.

3. **Manual** (~2 min):
   ```bash
   PREV=$(aws ecs list-task-definitions --family-prefix inframetrics-prod \
     --sort DESC --max-items 2 --query 'taskDefinitionArns[1]' --output text)

   gh workflow run cd.yml -f image_tag=<tag-anterior> \
     -f environment=production -f skip_migrations=true
   ```

> **Por qué el rollback es barato**: con blue/green la versión anterior sigue
> viva durante `termination_wait_minutes` (15 min por defecto). Revertir es
> re-apuntar el listener del ALB, no redesplegar. Con un rolling update habría
> que reconstruir y esperar minutos con el servicio degradado.
>
> **`skip_migrations=true` sólo si el rollback no cambia el esquema.** Si la
> versión anterior necesita un esquema distinto, hay que restaurar el snapshot
> que se tomó antes de migrar.

---

## Parte 4 — Load test

```bash
brew install k6    # o: docker run --rm -i grafana/k6

API_URL=$(cd iac/envs/prod && terraform output -raw api_url)
KEY=$(aws secretsmanager get-secret-value \
  --secret-id $(cd iac/envs/prod && terraform output -raw api_keys_secret_arn) \
  --query SecretString --output text | tr ',' '\n' | grep ':reader$' | cut -d: -f1)

# Empezar siempre por smoke: valida que todo responde antes de gastar plata
k6 run -e API_URL=$API_URL -e API_KEY=$KEY -e SCENARIO=smoke scripts/loadtest.js

# Rampa hasta encontrar el techo real
k6 run -e API_URL=$API_URL -e API_KEY=$KEY -e SCENARIO=capacity scripts/loadtest.js
```

**Qué mirar en el resultado:**

- `latency_cacheable p99` debe ser **marcadamente menor** que
  `latency_uncacheable p99`. Si son parecidos, el cache no está funcionando y
  todo el cálculo de `docs/CAPACITY.md` se cae.
- `rate_limited` mayor a 0 significa que el WAF o el rate limiter de la app
  están cortando: hay que subir el límite antes de seguir midiendo.
- El punto donde el p99 empieza a subir es la **capacidad real por task**. Ese
  número reemplaza la estimación de 500 RPS/worker.

Un test hacia 10k RPS con capacidad completa cuesta **$10-20**. No dejarlo
corriendo.

---

## Parte 5 — Destruir

```bash
cd iac/envs/prod

# Si deletion_protection quedó en true:
terraform apply -var="deletion_protection=false" -auto-approve

terraform destroy
```

**`terraform destroy` no borra todo.** Verificar y limpiar a mano:

```bash
# Snapshots de RDS (se cobran)
aws rds describe-db-snapshots --snapshot-type manual \
  --query "DBSnapshots[?starts_with(DBSnapshotIdentifier,'inframetrics')].DBSnapshotIdentifier"

# Log groups
aws logs describe-log-groups --log-group-name-prefix "/ecs/inframetrics" \
  --query 'logGroups[].logGroupName'

# Imágenes en ECR
aws ecr list-images --repository-name inframetrics-prod

# Secretos en ventana de recuperación (7 días por defecto)
aws secretsmanager list-secrets --include-planned-deletion \
  --query "SecretList[?starts_with(Name,'inframetrics')].Name"
```

Para borrar un secreto de inmediato:
```bash
aws secretsmanager delete-secret --secret-id <arn> --force-delete-without-recovery
```

---

## Referencia de variables de entorno

| Variable | Default | Notas |
|---|---|---|
| `ENVIRONMENT` | `local` | `production` activa validaciones extra |
| `DATABASE_URL` | localhost | En AWS se arma en el entrypoint desde el secreto |
| `DATABASE_READ_URL` | `null` | Réplica de lectura; si falta usa el primary |
| `REDIS_URL` | localhost | Si falla, la app degrada sin caerse |
| `API_KEYS` | vacío | `key:role,key:role`. **Obligatorio en producción** |
| `AUTH_ENABLED` | `true` | `false` sólo para tests |
| `DATABASE_POOL_SIZE` | `5` | Ver `docs/CAPACITY.md` antes de tocar |
| `DATABASE_MAX_OVERFLOW` | `10` | Idem |
| `ACCESS_LOG_SAMPLE_RATE` | `0.1` | Errores y requests lentas se loguean siempre |
| `RATE_LIMIT_READ_PER_MINUTE` | `6000` | Por API key |
| `WEB_CONCURRENCY` | nº de vCPUs | Workers de gunicorn |

**Ninguna credencial está en el código.** En producción `DATABASE_URL` y
`API_KEYS` se inyectan desde Secrets Manager vía el campo `secrets` de la task
definition, que nunca las expone en texto plano.
