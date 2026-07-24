# Guía de deploy — ambiente demo

Para desplegar el challenge en AWS, verificarlo, y destruirlo sin dejar nada
facturando.

**Costo: ~$0,22/hora.** Un ciclo completo de apply → verificar → destroy sale
menos de $1.

---

## 0. Antes de empezar — guardarraíles

**Esto va primero, no después.** El error más caro de un challenge es dejar
recursos prendidos sin darse cuenta.

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
echo "Cuenta: $ACCOUNT"

# Presupuesto con alerta al 80%
cat > /tmp/budget.json <<EOF
{
  "BudgetName": "challenge-demo",
  "BudgetLimit": {"Amount": "40", "Unit": "USD"},
  "TimeUnit": "MONTHLY",
  "BudgetType": "COST"
}
EOF

cat > /tmp/notifications.json <<EOF
[{
  "Notification": {
    "NotificationType": "ACTUAL",
    "ComparisonOperator": "GREATER_THAN",
    "Threshold": 80,
    "ThresholdType": "PERCENTAGE"
  },
  "Subscribers": [{"SubscriptionType": "EMAIL", "Address": "TU-EMAIL@example.com"}]
}]
EOF

aws budgets create-budget \
  --account-id "$ACCOUNT" \
  --budget file:///tmp/budget.json \
  --notifications-with-subscribers file:///tmp/notifications.json
```

También activá **Cost Anomaly Detection** desde la consola: detecta saltos que
un umbral fijo no captura.

---

## 1. Decidir el modo: con TLS o sin TLS

### Opción A — Con dominio propio (recomendado)

Un `.click` o `.link` en Route 53 cuesta **~$3/año** y la validación del
certificado es automática.

```bash
# 1. Comprobar disponibilidad
aws route53domains check-domain-availability \
  --domain-name inframetrics-demo.click --region us-east-1

# 2. Registrarlo (tarda 10-15 min; requiere datos de contacto)
#    Se hace desde la consola: Route 53 → Registered domains → Register

# 3. Pedir el certificado
CERT_ARN=$(aws acm request-certificate \
  --domain-name "api.inframetrics-demo.click" \
  --validation-method DNS \
  --region us-east-1 \
  --query CertificateArn --output text)

# 4. Crear el registro de validación (automático si el dominio está en Route 53)
aws acm describe-certificate --certificate-arn "$CERT_ARN" \
  --query 'Certificate.DomainValidationOptions[0].ResourceRecord'

# 5. Esperar a que quede ISSUED (5-30 min)
aws acm wait certificate-validated --certificate-arn "$CERT_ARN"
echo "$CERT_ARN"
```

Ese ARN va en `terraform.tfvars`.

### Opción B — Sin dominio (HTTP)

Dejá `certificate_arn` comentado. El ALB expone HTTP en el puerto 80.

> **Es una demo, no producción.** Sin TLS las API keys viajan en claro. El
> Terraform lo marca con el tag `InsecureTransport = true` y la variable se
> documenta como no apta para producción.
>
> **Para la defensa**: decilo vos antes de que te lo pregunten. *"Desplegué sin
> TLS porque no tenía dominio; el módulo soporta ambos modos y en producción
> `certificate_arn` es obligatorio."* Eso es mejor que que lo descubran ellos.

---

## 2. Desplegar

```bash
cd iac/envs/demo
cp terraform.tfvars.example terraform.tfvars
# editar: emails de alerta, y certificate_arn si elegiste la opción A

terraform init
terraform plan -out=tfplan     # revisar: ~75 recursos
terraform apply tfplan
```

**Tarda 12-18 minutos.** RDS es lo más lento (~10 min), ElastiCache le sigue.

El servicio de ECS va a quedar sin tasks sanas hasta que exista una imagen en
ECR. Es esperado.

```bash
terraform output
```

---

## 3. Construir y subir la imagen

```bash
ECR=$(terraform output -raw ecr_repository_url)
REGION=us-east-1

aws ecr get-login-password --region $REGION \
  | docker login --username AWS --password-stdin "${ECR%%/*}"

cd ../../../api
TAG="sha-$(git rev-parse --short=12 HEAD 2>/dev/null || date +%s)"

docker buildx build --platform linux/arm64 \
  -t "$ECR:$TAG" --push .
```

> **`--platform linux/arm64` no es opcional.** Las tasks corren en Graviton. Una
> imagen amd64 falla al arrancar con un error de `exec format` que no es obvio
> desde los logs de ECS.

---

## 4. Migraciones

Se ejecutan **dentro de la VPC**, con el mismo rol y secretos que la app. La
base nunca se expone a internet.

```bash
cd ../iac/envs/demo

CLUSTER=$(terraform output -raw ecs_cluster_name)
FAMILY=$(terraform output -raw task_definition_family)
SUBNETS=$(aws ec2 describe-subnets \
  --filters "Name=tag:Name,Values=inframetrics-demo-private-*" \
  --query 'Subnets[].SubnetId' --output text | tr '\t' ',')
SG=$(aws ec2 describe-security-groups \
  --filters "Name=tag:Name,Values=inframetrics-demo-ecs-sg" \
  --query 'SecurityGroups[0].GroupId' --output text)

TASK=$(aws ecs run-task --cluster "$CLUSTER" \
  --task-definition "$FAMILY" --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SG],assignPublicIp=DISABLED}" \
  --overrides '{"containerOverrides":[{"name":"api","command":["export DATABASE_URL=\"postgresql+asyncpg://$DB_USER:$DB_PASSWORD@$DB_HOST:5432/$DB_NAME\" && exec alembic upgrade head"]}]}' \
  --query 'tasks[0].taskArn' --output text)

aws ecs wait tasks-stopped --cluster "$CLUSTER" --tasks "$TASK"
aws ecs describe-tasks --cluster "$CLUSTER" --tasks "$TASK" \
  --query 'tasks[0].containers[0].exitCode'   # debe ser 0
```

### Cargar datos de demo

Mismo mecanismo, otro comando:

```bash
aws ecs run-task --cluster "$CLUSTER" \
  --task-definition "$FAMILY" --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SG],assignPublicIp=DISABLED}" \
  --overrides '{"containerOverrides":[{"name":"api","command":["export DATABASE_URL=\"postgresql+asyncpg://$DB_USER:$DB_PASSWORD@$DB_HOST:5432/$DB_NAME\" && python -m scripts.seed && python -m app.jobs.precompute --days 90"]}]}'
```

---

## 5. Desplegar la aplicación

```bash
# Apuntar la task definition a la imagen recién subida
terraform apply -var="image_tag=$TAG" -auto-approve

SERVICE=$(terraform output -raw ecs_service_name)
aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" \
  --force-new-deployment

aws ecs wait services-stable --cluster "$CLUSTER" --services "$SERVICE"
```

---

## 6. Verificar

```bash
API_URL=$(terraform output -raw api_url)
echo "$API_URL"

# Health
curl -s "$API_URL/health/ready" | jq

# API key real desde Secrets Manager
KEY=$(aws secretsmanager get-secret-value \
  --secret-id "$(terraform output -raw api_keys_secret_arn)" \
  --query SecretString --output text | tr ',' '\n' | grep ':reader$' | cut -d: -f1)

curl -s -H "X-API-Key: $KEY" "$API_URL/api/v1/services" | jq '.data[] | {id, tier}'

# Disponibilidad con la estrategia híbrida
curl -s -H "X-API-Key: $KEY" \
  "$API_URL/api/v1/services/svc_checkout/availability?from=2026-05-01&to=2026-05-31" \
  | jq '{uptime: .data.uptime_percentage, slo: .data.slo_status, meta}'
```

### Verificaciones que valen para la defensa

```bash
# 1. El cache en AWS
../../../scripts/verify_cache.sh "$API_URL" "$KEY"

# 2. Load test contra el deploy real — ESTE es el número que falta
k6 run -e API_URL="$API_URL" -e API_KEY="$KEY" \
  -e SCENARIO=smoke ../../../scripts/loadtest.js

# 3. Alta disponibilidad: matar una task y ver que el servicio sigue
TASK_ID=$(aws ecs list-tasks --cluster "$CLUSTER" --service-name "$SERVICE" \
  --query 'taskArns[0]' --output text)
aws ecs stop-task --cluster "$CLUSTER" --task "$TASK_ID" --reason "prueba de resiliencia"

# En otra terminal, mientras tanto:
while true; do curl -s -o /dev/null -w "%{http_code} " "$API_URL/health/ready"; sleep 1; done
# Deberían seguir siendo 200: la otra task absorbe el tráfico

# 4. Dashboard
open "$(terraform output -raw dashboard_url)"
```

**Capturá pantalla de todo esto.** Es la evidencia de que el deploy fue real.

---

## 7. Destruir

```bash
terraform destroy
```

`deletion_protection = false` en demo hace que funcione sin pasos manuales.

### Verificar que no quedó nada facturando

```bash
# Snapshots de RDS
aws rds describe-db-snapshots --snapshot-type manual \
  --query "DBSnapshots[?starts_with(DBSnapshotIdentifier,'inframetrics')].DBSnapshotIdentifier"

# Log groups
aws logs describe-log-groups --log-group-name-prefix "/ecs/inframetrics" \
  --query 'logGroups[].logGroupName'

# Imágenes en ECR
aws ecr describe-repositories \
  --query "repositories[?starts_with(repositoryName,'inframetrics')].repositoryName"

# Secretos en ventana de recuperación
aws secretsmanager list-secrets --include-planned-deletion \
  --query "SecretList[?starts_with(Name,'inframetrics')].Name"
```

Borrar lo que quede:

```bash
aws secretsmanager delete-secret --secret-id <arn> --force-delete-without-recovery
aws logs delete-log-group --log-group-name <nombre>
```

---

## Costos — detalle

Cuenta nueva con free tier vigente:

| Concepto | USD/semana | Nota |
|---|---:|---|
| VPC Endpoints (5 × 2 AZ) | 16,80 | 45% del total |
| ECS Fargate (2 tasks ARM64) | 13,27 | |
| ALB (fijo + LCU) | 4,28 | |
| WAF | 2,25 | |
| KMS + Secrets Manager | 0,45 | |
| **RDS db.t4g.micro** | **0,00** | free tier 750 h/mes |
| **ElastiCache t4g.micro** | **0,00** | free tier 750 h/mes |
| **CloudWatch, ECR** | **0,00** | dentro del free tier |
| **TOTAL** | **37,05** | |

```
por hora : $0,22
4 horas  : $0,88     ← apply, verificar, destroy
un día   : $5,29
la semana: $37,05
```

**Recomendación: no lo dejes prendido.** Hacé el ciclo completo, capturá
evidencia, destruí. Repetirlo cuesta menos de $1 cada vez.

### Por qué los VPC Endpoints dominan

Son el 45% del costo, y es una consecuencia directa de la decisión de **no usar
NAT Gateway**. A escala de producción esa decisión ahorra dinero; a escala demo
el costo fijo pesa más.

La alternativa —tasks en subnet pública con security groups estrictos— sería
gratis, pero pierde el argumento de "las tasks no tienen salida a internet".
Preferí mantener la arquitectura fiel a lo documentado en `ARCHITECTURE.md`.

---

## Paridad demo ↔ producción

Lo que **cambia** (escala):

| | demo | prod |
|---|---|---|
| AZs | 2 | 3 |
| Tasks | 2 (máx 4) | 21 (máx 63) |
| RDS | t4g.micro, sin Multi-AZ ni réplica | r6g.xlarge Multi-AZ + réplica |
| Cache | t4g.micro sin réplica | r7g.large + réplica |
| Deploy | rolling (ECS) | blue/green (CodeDeploy) |
| Protección de borrado | off | on |

Lo que **NO cambia** (estructura):

Topología de red · Cadena de security groups · Roles de IAM · Health checks ·
WAF · Autoscaling · Observabilidad · Estrategia de secretos

**Esa es la respuesta a la pregunta de multi-ambiente del challenge**: los
módulos son idénticos, sólo cambian los valores. Un bug de configuración en un
security group aparece en demo igual que aparecería en producción. Ver
`docs/OPERATIONS.md` §1.
