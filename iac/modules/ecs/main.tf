# ECS Fargate: cluster, servicio, autoscaling, cache y job programado.
#
# Decisión Fargate vs EC2: Fargate no requiere gestionar AMIs, parches ni
# capacity providers. Para un equipo de una persona el ahorro operativo supera
# el sobrecosto por vCPU. A escala sostenida de 10k RPS un mix con EC2 Spot
# sería más barato; está documentado como evolución en COST.md.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

# --- ECR ---

resource "aws_ecr_repository" "app" {
  name                 = var.name_prefix
  image_tag_mutability = "IMMUTABLE" # un tag nunca cambia de contenido

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = var.kms_key_arn
  }

  tags = var.tags
}

resource "aws_ecr_lifecycle_policy" "app" {
  repository = aws_ecr_repository.app.name

  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Conservar las ultimas 20 imagenes etiquetadas"
        selection = {
          tagStatus     = "tagged"
          tagPrefixList = ["v", "sha-"]
          countType     = "imageCountMoreThan"
          countNumber   = 20
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Borrar imagenes sin tag despues de 1 dia"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = 1
        }
        action = { type = "expire" }
      },
    ]
  })
}

# --- ElastiCache ---
#
# El cache es lo que hace viable 10k RPS: absorbe el grueso de las lecturas
# antes de que lleguen a Postgres.

# Nota: a diferencia de otros recursos, aws_elasticache_subnet_group NO acepta
# name_prefix — sólo name. Es una inconsistencia del provider de AWS.
resource "aws_elasticache_subnet_group" "main" {
  name       = "${var.name_prefix}-cache"
  subnet_ids = var.private_subnet_ids

  tags = var.tags
}

resource "aws_elasticache_replication_group" "main" {
  replication_group_id = "${var.name_prefix}-cache"
  description          = "Cache de lecturas de ${var.name_prefix}"

  engine         = "redis"
  engine_version = "7.1"
  node_type      = var.cache_node_type
  port           = 6379

  num_cache_clusters         = var.cache_replicas + 1
  automatic_failover_enabled = var.cache_replicas > 0
  multi_az_enabled           = var.cache_replicas > 0

  subnet_group_name  = aws_elasticache_subnet_group.main.name
  security_group_ids = [var.cache_security_group_id]

  at_rest_encryption_enabled = true
  transit_encryption_enabled = false # dentro de la VPC, y TLS agrega latencia
  kms_key_id                 = var.kms_key_arn

  # allkeys-lru: si el cache se llena, expulsa lo menos usado. Preferible a
  # rechazar escrituras, porque el cache es un optimizador, no la verdad.
  parameter_group_name = aws_elasticache_parameter_group.main.name

  snapshot_retention_limit = 0 # el cache es reconstruible: no vale la pena
  maintenance_window       = "tue:05:00-tue:06:00"

  auto_minor_version_upgrade = true
  apply_immediately          = false

  tags = merge(var.tags, { Name = "${var.name_prefix}-cache" })
}

# Mismo caso que el subnet group: sólo acepta name.
# Sin create_before_destroy: al no haber name_prefix, un reemplazo colisionaría
# con el nombre del recurso existente.
resource "aws_elasticache_parameter_group" "main" {
  name   = "${var.name_prefix}-redis7"
  family = "redis7"

  parameter {
    name  = "maxmemory-policy"
    value = "allkeys-lru"
  }

  tags = var.tags
}

# --- Cluster ---

resource "aws_ecs_cluster" "main" {
  name = var.name_prefix

  setting {
    name  = "containerInsights"
    value = var.container_insights ? "enabled" : "disabled"
  }

  configuration {
    execute_command_configuration {
      kms_key_id = var.kms_key_arn
      logging    = "OVERRIDE"

      log_configuration {
        cloud_watch_log_group_name = aws_cloudwatch_log_group.exec.name
      }
    }
  }

  tags = var.tags
}

resource "aws_ecs_cluster_capacity_providers" "main" {
  cluster_name       = aws_ecs_cluster.main.name
  capacity_providers = ["FARGATE", "FARGATE_SPOT"]

  # Base de tasks on-demand para garantizar disponibilidad, y el resto
  # repartido entre on-demand y Spot para bajar el costo del pico.
  default_capacity_provider_strategy {
    capacity_provider = "FARGATE"
    base              = var.fargate_base_count
    weight            = var.fargate_weight
  }

  dynamic "default_capacity_provider_strategy" {
    for_each = var.fargate_spot_weight > 0 ? [1] : []
    content {
      capacity_provider = "FARGATE_SPOT"
      base              = 0
      weight            = var.fargate_spot_weight
    }
  }
}

# --- Logs ---

resource "aws_cloudwatch_log_group" "app" {
  name              = "/ecs/${var.name_prefix}/app"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.log_kms_key_arn

  tags = var.tags
}

resource "aws_cloudwatch_log_group" "exec" {
  name              = "/ecs/${var.name_prefix}/exec"
  retention_in_days = 30

  tags = var.tags
}

resource "aws_cloudwatch_log_group" "job" {
  name              = "/ecs/${var.name_prefix}/precompute"
  retention_in_days = var.log_retention_days

  tags = var.tags
}

# --- Task definition ---

locals {
  db_url_write = "postgresql+asyncpg://${var.db_username}:$${DB_PASSWORD}@${var.db_endpoint}:5432/${var.db_name}"

  common_environment = [
    { name = "ENVIRONMENT", value = var.environment },
    { name = "LOG_LEVEL", value = var.log_level },
    { name = "REDIS_URL", value = "redis://${aws_elasticache_replication_group.main.primary_endpoint_address}:6379/0" },
    { name = "WEB_CONCURRENCY", value = tostring(var.workers_per_task) },
    { name = "DB_HOST", value = var.db_endpoint },
    { name = "DB_READ_HOST", value = var.db_read_endpoint },
    { name = "DB_NAME", value = var.db_name },
    { name = "DB_USER", value = var.db_username },
  ]

  common_secrets = [
    {
      name      = "DB_PASSWORD"
      valueFrom = "${var.db_secret_arn}:password::"
    },
    {
      name      = "API_KEYS"
      valueFrom = var.api_keys_secret_arn
    },
  ]
}

resource "aws_ecs_task_definition" "app" {
  family                   = var.name_prefix
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.task_cpu
  memory                   = var.task_memory

  execution_role_arn = var.execution_role_arn
  task_role_arn      = var.task_role_arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64" # Graviton: ~20% más barato a igual performance
  }

  container_definitions = jsonencode([
    {
      name      = "api"
      image     = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"
      essential = true

      portMappings = [
        {
          containerPort = var.app_port
          protocol      = "tcp"
          name          = "http"
        }
      ]

      # El entrypoint arma DATABASE_URL a partir del secreto inyectado,
      # de modo que la contraseña nunca aparece en la task definition.
      entryPoint = ["/bin/sh", "-c"]
      command = [
        join(" ", [
          "export DATABASE_URL=\"postgresql+asyncpg://$DB_USER:$DB_PASSWORD@$DB_HOST:5432/$DB_NAME\" &&",
          "export DATABASE_READ_URL=\"postgresql+asyncpg://$DB_USER:$DB_PASSWORD@$DB_READ_HOST:5432/$DB_NAME\" &&",
          "exec gunicorn app.main:app -c gunicorn.conf.py",
        ])
      ]

      environment = local.common_environment
      secrets     = local.common_secrets

      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.app.name
          "awslogs-region"        = var.region
          "awslogs-stream-prefix" = "api"
        }
      }

      healthCheck = {
        command     = ["CMD-SHELL", "curl -fsS http://localhost:${var.app_port}/health/live || exit 1"]
        interval    = 30
        timeout     = 5
        retries     = 3
        startPeriod = 30
      }

      # Endurecimiento del contenedor.
      readonlyRootFilesystem = false # gunicorn escribe archivos temporales
      user                   = "1001:1001"

      ulimits = [
        {
          name      = "nofile"
          softLimit = 65536
          hardLimit = 65536
        }
      ]
    }
  ])

  tags = var.tags
}

# --- Servicio ---

resource "aws_ecs_service" "app" {
  name            = var.name_prefix
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.app.arn
  desired_count   = var.desired_count

  launch_type = null # lo define el capacity provider strategy del cluster

  network_configuration {
    subnets          = var.private_subnet_ids
    security_groups  = [var.ecs_security_group_id]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = var.blue_target_group_arn
    container_name   = "api"
    container_port   = var.app_port
  }

  # Tiempo de gracia antes de que el ALB empiece a evaluar la salud:
  # evita que tasks recién arrancadas se marquen como unhealthy.
  health_check_grace_period_seconds = 60

  deployment_controller {
    type = var.deployment_controller # CODE_DEPLOY para blue/green
  }

  # Circuit breaker: si el deploy no estabiliza, ECS revierte solo.
  # Es el rollback automático que pide el enunciado.
  dynamic "deployment_circuit_breaker" {
    for_each = var.deployment_controller == "ECS" ? [1] : []
    content {
      enable   = true
      rollback = true
    }
  }

  # Reparte las tasks entre AZs y luego entre instancias: una AZ caída
  # no se lleva más que su proporción de capacidad.
  ordered_placement_strategy {
    type  = "spread"
    field = "attribute:ecs.availability-zone"
  }

  enable_execute_command = var.enable_execute_command
  propagate_tags         = "SERVICE"

  tags = var.tags

  lifecycle {
    # CodeDeploy gestiona estos campos durante el blue/green.
    ignore_changes = [task_definition, load_balancer, desired_count]
  }

  depends_on = [aws_ecs_cluster_capacity_providers.main]
}

# --- Autoscaling ---

resource "aws_appautoscaling_target" "app" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.main.name}/${aws_ecs_service.app.name}"
  scalable_dimension = "ecs:service:DesiredCount"

  min_capacity = var.min_capacity
  max_capacity = var.max_capacity

  tags = var.tags
}

# Política principal: requests por target.
# Es la métrica que mejor correlaciona con la carga real de esta API, mejor
# que CPU: un pico de tráfico se ve acá antes de que la CPU reaccione.
resource "aws_appautoscaling_policy" "requests" {
  name               = "${var.name_prefix}-scale-on-requests"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.app.service_namespace
  resource_id        = aws_appautoscaling_target.app.resource_id
  scalable_dimension = aws_appautoscaling_target.app.scalable_dimension

  target_tracking_scaling_policy_configuration {
    target_value = var.target_requests_per_task

    predefined_metric_specification {
      predefined_metric_type = "ALBRequestCountPerTarget"
      resource_label         = "${var.alb_arn_suffix}/${var.blue_target_group_arn_suffix}"
    }

    scale_in_cooldown  = 300 # bajar despacio: evita flapping
    scale_out_cooldown = 60  # subir rápido: el tráfico no espera
  }
}

# Política de respaldo por CPU: cubre el caso de requests lentas que consumen
# CPU sin aumentar el conteo por target.
resource "aws_appautoscaling_policy" "cpu" {
  name               = "${var.name_prefix}-scale-on-cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.app.service_namespace
  resource_id        = aws_appautoscaling_target.app.resource_id
  scalable_dimension = aws_appautoscaling_target.app.scalable_dimension

  target_tracking_scaling_policy_configuration {
    target_value = 65

    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }

    scale_in_cooldown  = 300
    scale_out_cooldown = 60
  }
}

# --- Job de precómputo (ECS Scheduled Task) ---

resource "aws_ecs_task_definition" "precompute" {
  family                   = "${var.name_prefix}-precompute"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024

  execution_role_arn = var.execution_role_arn
  task_role_arn      = var.task_role_arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([
    {
      name      = "precompute"
      image     = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"
      essential = true

      entryPoint = ["/bin/sh", "-c"]
      command = [
        join(" ", [
          "export DATABASE_URL=\"postgresql+asyncpg://$DB_USER:$DB_PASSWORD@$DB_HOST:5432/$DB_NAME\" &&",
          "exec python -m app.jobs.precompute --days 3",
        ])
      ]

      environment = local.common_environment
      secrets     = local.common_secrets

      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.job.name
          "awslogs-region"        = var.region
          "awslogs-stream-prefix" = "precompute"
        }
      }
    }
  ])

  tags = var.tags
}

resource "aws_scheduler_schedule" "precompute" {
  name        = "${var.name_prefix}-precompute"
  description = "Recalcula las ventanas de disponibilidad cerradas"
  group_name  = "default"

  flexible_time_window {
    mode = "OFF"
  }

  # 00:30 UTC: después de que cierra el día, antes del horario laboral.
  schedule_expression          = var.precompute_schedule
  schedule_expression_timezone = "UTC"

  target {
    arn      = aws_ecs_cluster.main.arn
    role_arn = aws_iam_role.scheduler.arn

    ecs_parameters {
      task_definition_arn = aws_ecs_task_definition.precompute.arn
      launch_type         = "FARGATE"
      task_count          = 1

      network_configuration {
        subnets          = var.private_subnet_ids
        security_groups  = [var.ecs_security_group_id]
        assign_public_ip = false
      }
    }

    retry_policy {
      maximum_retry_attempts       = 2
      maximum_event_age_in_seconds = 3600
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name_prefix = "${var.name_prefix}-sched-"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "scheduler.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy" "scheduler" {
  name_prefix = "${var.name_prefix}-sched-"
  role        = aws_iam_role.scheduler.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["ecs:RunTask"]
        Resource = ["${aws_ecs_task_definition.precompute.arn_without_revision}:*"]
        Condition = {
          ArnLike = {
            "ecs:cluster" = aws_ecs_cluster.main.arn
          }
        }
      },
      {
        Effect   = "Allow"
        Action   = ["iam:PassRole"]
        Resource = [var.execution_role_arn, var.task_role_arn]
        Condition = {
          StringLike = {
            "iam:PassedToService" = "ecs-tasks.amazonaws.com"
          }
        }
      },
    ]
  })
}
