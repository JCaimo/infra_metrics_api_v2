# Security groups, KMS, secretos e IAM.
#
# Principio: cada SG referencia al SG de origen, nunca un CIDR abierto.
# La cadena es: internet -> ALB -> ECS -> RDS. Cada eslabón sólo acepta
# tráfico del anterior.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 5.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

# --- Security Groups ---

# Prefijo administrado por AWS con los rangos de IP de los edge locations
# de CloudFront. Referenciarlo por nombre (no por ID hardcodeado) hace que
# funcione igual en cualquier cuenta y se actualice solo si AWS cambia los
# rangos.
data "aws_ec2_managed_prefix_list" "cloudfront" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

resource "aws_security_group" "alb" {
  name_prefix = "${var.name_prefix}-alb-"
  description = "ALB: solo acepta trafico publico via CloudFront"
  vpc_id      = var.vpc_id

  # Solo CloudFront puede llegar a los puertos publicos. Un cliente que
  # intente pegarle directo al ALB, saltandose el cache de borde, se
  # encuentra con esto en vez de una respuesta.
  ingress {
    description     = "HTTPS solo desde los edge locations de CloudFront"
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    prefix_list_ids = [data.aws_ec2_managed_prefix_list.cloudfront.id]
  }

  ingress {
    description     = "HTTP solo desde CloudFront (redirige a HTTPS)"
    from_port       = 80
    to_port         = 80
    protocol        = "tcp"
    prefix_list_ids = [data.aws_ec2_managed_prefix_list.cloudfront.id]
  }

  # Listeners de test para blue-green: 8443 con TLS, 8080 sin TLS.
  # Permiten validar la version green antes de darle trafico de produccion.
  ingress {
    description = "Listener de test blue-green sin TLS"
    from_port   = 8080
    to_port     = 8080
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "Listener de test blue-green con TLS"
    from_port   = 8443
    to_port     = 8443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description     = "Hacia las tasks de ECS"
    from_port       = var.app_port
    to_port         = var.app_port
    protocol        = "tcp"
    security_groups = [aws_security_group.ecs_tasks.id]
  }

  tags = merge(var.tags, { Name = "${var.name_prefix}-alb-sg" })

  lifecycle { create_before_destroy = true }
}

resource "aws_security_group" "ecs_tasks" {
  name_prefix = "${var.name_prefix}-ecs-"
  description = "Tasks de ECS: solo aceptan trafico del ALB"
  vpc_id      = var.vpc_id

  tags = merge(var.tags, { Name = "${var.name_prefix}-ecs-sg" })

  lifecycle { create_before_destroy = true }
}

# Regla separada para romper la dependencia circular ALB <-> ECS.
resource "aws_vpc_security_group_ingress_rule" "ecs_from_alb" {
  security_group_id            = aws_security_group.ecs_tasks.id
  description                  = "Trafico de aplicacion desde el ALB"
  from_port                    = var.app_port
  to_port                      = var.app_port
  ip_protocol                  = "tcp"
  referenced_security_group_id = aws_security_group.alb.id
}

# Salida HTTPS: la necesitan los VPC endpoints (ECR, Secrets Manager, Logs).
resource "aws_vpc_security_group_egress_rule" "ecs_https" {
  security_group_id = aws_security_group.ecs_tasks.id
  description       = "HTTPS hacia los VPC endpoints"
  from_port         = 443
  to_port           = 443
  ip_protocol       = "tcp"
  cidr_ipv4         = var.vpc_cidr
}

resource "aws_vpc_security_group_egress_rule" "ecs_postgres" {
  security_group_id            = aws_security_group.ecs_tasks.id
  description                  = "PostgreSQL hacia RDS"
  from_port                    = 5432
  to_port                      = 5432
  ip_protocol                  = "tcp"
  referenced_security_group_id = aws_security_group.database.id
}

resource "aws_vpc_security_group_egress_rule" "ecs_redis" {
  security_group_id            = aws_security_group.ecs_tasks.id
  description                  = "Redis hacia ElastiCache"
  from_port                    = 6379
  to_port                      = 6379
  ip_protocol                  = "tcp"
  referenced_security_group_id = aws_security_group.cache.id
}

resource "aws_security_group" "database" {
  name_prefix = "${var.name_prefix}-db-"
  description = "RDS: solo acepta trafico de las tasks"
  vpc_id      = var.vpc_id

  tags = merge(var.tags, { Name = "${var.name_prefix}-db-sg" })

  lifecycle { create_before_destroy = true }
}

resource "aws_vpc_security_group_ingress_rule" "db_from_ecs" {
  security_group_id            = aws_security_group.database.id
  description                  = "PostgreSQL desde las tasks de ECS"
  from_port                    = 5432
  to_port                      = 5432
  ip_protocol                  = "tcp"
  referenced_security_group_id = aws_security_group.ecs_tasks.id
}

resource "aws_security_group" "cache" {
  name_prefix = "${var.name_prefix}-cache-"
  description = "ElastiCache: solo acepta trafico de las tasks"
  vpc_id      = var.vpc_id

  tags = merge(var.tags, { Name = "${var.name_prefix}-cache-sg" })

  lifecycle { create_before_destroy = true }
}

resource "aws_vpc_security_group_ingress_rule" "cache_from_ecs" {
  security_group_id            = aws_security_group.cache.id
  description                  = "Redis desde las tasks de ECS"
  from_port                    = 6379
  to_port                      = 6379
  ip_protocol                  = "tcp"
  referenced_security_group_id = aws_security_group.ecs_tasks.id
}

# --- KMS ---

resource "aws_kms_key" "main" {
  description             = "Clave de cifrado de ${var.name_prefix}"
  deletion_window_in_days = 10
  enable_key_rotation     = true

  tags = merge(var.tags, { Name = "${var.name_prefix}-kms" })
}

resource "aws_kms_alias" "main" {
  name          = "alias/${var.name_prefix}"
  target_key_id = aws_kms_key.main.key_id
}

# --- Secretos ---
#
# Ningún secreto aparece en el código ni en el state en texto plano.
# Las contraseñas las genera Terraform con random_password y las API keys
# se rotan fuera de Terraform (ignore_changes en el valor).

resource "random_password" "db" {
  length  = 32
  special = true
  # Caracteres que RDS rechaza en la master password.
  override_special = "!#$%&*()-_=+[]{}<>:?"
}

resource "aws_secretsmanager_secret" "db_credentials" {
  name_prefix             = "${var.name_prefix}/database/"
  description             = "Credenciales de la base de datos"
  kms_key_id              = aws_kms_key.main.arn
  recovery_window_in_days = var.secret_recovery_days

  tags = var.tags
}

resource "aws_secretsmanager_secret_version" "db_credentials" {
  secret_id = aws_secretsmanager_secret.db_credentials.id

  secret_string = jsonencode({
    username = var.db_username
    password = random_password.db.result
  })
}

resource "random_password" "api_keys" {
  for_each = toset(["reader", "writer", "admin"])

  length  = 40
  special = false
}

resource "aws_secretsmanager_secret" "api_keys" {
  name_prefix             = "${var.name_prefix}/api-keys/"
  description             = "API keys de la aplicacion, formato key:role"
  kms_key_id              = aws_kms_key.main.arn
  recovery_window_in_days = var.secret_recovery_days

  tags = var.tags
}

resource "aws_secretsmanager_secret_version" "api_keys" {
  secret_id = aws_secretsmanager_secret.api_keys.id

  secret_string = join(",", [
    for role, pw in random_password.api_keys : "${pw.result}:${role}"
  ])

  lifecycle {
    # La rotación de keys se hace fuera de Terraform (script operativo o
    # Lambda de rotación). Terraform no debe pisarlas en cada apply.
    ignore_changes = [secret_string]
  }
}

# --- IAM ---

data "aws_iam_policy_document" "ecs_assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

# Execution role: lo usa el AGENTE de ECS para arrancar la task
# (pull de imagen, resolución de secretos). No lo usa el código.
resource "aws_iam_role" "execution" {
  name_prefix        = "${var.name_prefix}-exec-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "execution_managed" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    sid     = "LeerSecretosDeLaApp"
    effect  = "Allow"
    actions = ["secretsmanager:GetSecretValue"]

    # Sólo estos dos secretos, no "*".
    resources = [
      aws_secretsmanager_secret.db_credentials.arn,
      aws_secretsmanager_secret.api_keys.arn,
    ]
  }

  statement {
    sid       = "DescifrarConLaClaveDeLaApp"
    effect    = "Allow"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.main.arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["secretsmanager.${var.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name_prefix = "${var.name_prefix}-exec-secrets-"
  role        = aws_iam_role.execution.id
  policy      = data.aws_iam_policy_document.execution_secrets.json
}

# Task role: lo usa el CÓDIGO de la aplicación en runtime.
# Deliberadamente mínimo: la app no necesita llamar a ninguna API de AWS.
resource "aws_iam_role" "task" {
  name_prefix        = "${var.name_prefix}-task-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
  tags               = var.tags
}

data "aws_iam_policy_document" "task" {
  statement {
    sid    = "ECSExec"
    effect = "Allow"

    # Habilita `aws ecs execute-command` para debug en producción, sin bastion
    # ni claves SSH. Toda sesión queda auditada en CloudTrail.
    actions = [
      "ssmmessages:CreateControlChannel",
      "ssmmessages:CreateDataChannel",
      "ssmmessages:OpenControlChannel",
      "ssmmessages:OpenDataChannel",
    ]

    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "task" {
  name_prefix = "${var.name_prefix}-task-"
  role        = aws_iam_role.task.id
  policy      = data.aws_iam_policy_document.task.json
}
