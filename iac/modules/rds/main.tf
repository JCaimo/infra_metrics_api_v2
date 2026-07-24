# PostgreSQL en RDS con Multi-AZ y réplica de lectura.
#
# Decisión: RDS PostgreSQL sobre Aurora.
# Aurora escala mejor y falla sobre más rápido (~30s vs ~90s), pero cuesta
# aproximadamente el doble. Con un perfil de 10k RPS de LECTURA que resolvemos
# con cache (hit rate esperado >90%), la carga real que llega a la base es de
# cientos de RPS. RDS Multi-AZ + 1 réplica alcanza. La migración a Aurora es
# posible después sin cambiar la aplicación: es el mismo protocolo.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

resource "aws_db_subnet_group" "main" {
  name_prefix = "${var.name_prefix}-db-"
  subnet_ids  = var.subnet_ids

  tags = merge(var.tags, { Name = "${var.name_prefix}-db-subnet-group" })
}

resource "aws_db_parameter_group" "main" {
  name_prefix = "${var.name_prefix}-pg16-"
  family      = "postgres16"

  # Loguea toda query que tarde más de 1s: la base de la investigación
  # de latencia cuando el p99 se dispara.
  parameter {
    name  = "log_min_duration_statement"
    value = "1000"
  }

  parameter {
    name  = "log_connections"
    value = "1"
  }

  # pg_stat_statements permite ver las queries más costosas de forma agregada.
  parameter {
    name         = "shared_preload_libraries"
    value        = "pg_stat_statements"
    apply_method = "pending-reboot"
  }

  tags = var.tags

  lifecycle { create_before_destroy = true }
}

resource "aws_db_instance" "primary" {
  identifier_prefix = "${var.name_prefix}-primary-"

  engine         = "postgres"
  engine_version = var.engine_version
  instance_class = var.instance_class

  allocated_storage     = var.allocated_storage
  max_allocated_storage = var.max_allocated_storage
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = var.kms_key_arn

  db_name  = var.database_name
  username = var.db_username
  password = var.db_password
  port     = 5432

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [var.security_group_id]
  publicly_accessible    = false

  # Multi-AZ: failover automático a la standby en otra AZ. Es el mecanismo
  # principal de alta disponibilidad de la capa de datos.
  multi_az = var.multi_az

  backup_retention_period = var.backup_retention_days
  backup_window           = "03:00-04:00"
  maintenance_window      = "Mon:04:00-Mon:05:00"
  copy_tags_to_snapshot   = true

  auto_minor_version_upgrade = true
  apply_immediately          = false

  performance_insights_enabled    = var.performance_insights_enabled
  performance_insights_kms_key_id = var.performance_insights_enabled ? var.kms_key_arn : null
  monitoring_interval             = var.enhanced_monitoring_interval
  monitoring_role_arn = (
    var.enhanced_monitoring_interval > 0 ? aws_iam_role.monitoring[0].arn : null
  )

  enabled_cloudwatch_logs_exports = ["postgresql", "upgrade"]

  parameter_group_name = aws_db_parameter_group.main.name

  # Protección contra borrado accidental en producción.
  deletion_protection       = var.deletion_protection
  skip_final_snapshot       = var.skip_final_snapshot
  final_snapshot_identifier = var.skip_final_snapshot ? null : "${var.name_prefix}-final-${formatdate("YYYYMMDDhhmmss", timestamp())}"

  tags = merge(var.tags, { Name = "${var.name_prefix}-primary" })

  lifecycle {
    ignore_changes = [final_snapshot_identifier, password]
  }
}

# Réplica de lectura. La aplicación la usa vía DATABASE_READ_URL para todo
# el tráfico GET, dejando el primary para escrituras y para el job.
resource "aws_db_instance" "replica" {
  count = var.read_replica_count

  identifier_prefix   = "${var.name_prefix}-replica-${count.index}-"
  replicate_source_db = aws_db_instance.primary.identifier
  instance_class      = var.replica_instance_class

  vpc_security_group_ids = [var.security_group_id]
  publicly_accessible    = false

  # Las réplicas no necesitan backup propio: se reconstruyen del primary.
  backup_retention_period = 0
  skip_final_snapshot     = true

  performance_insights_enabled = var.performance_insights_enabled
  monitoring_interval          = var.enhanced_monitoring_interval
  monitoring_role_arn = (
    var.enhanced_monitoring_interval > 0 ? aws_iam_role.monitoring[0].arn : null
  )

  auto_minor_version_upgrade = true

  tags = merge(var.tags, { Name = "${var.name_prefix}-replica-${count.index}" })
}

# --- Enhanced monitoring ---

resource "aws_iam_role" "monitoring" {
  count = var.enhanced_monitoring_interval > 0 ? 1 : 0

  name_prefix = "${var.name_prefix}-rds-mon-"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "monitoring.rds.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy_attachment" "monitoring" {
  count = var.enhanced_monitoring_interval > 0 ? 1 : 0

  role       = aws_iam_role.monitoring[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole"
}
