# Observabilidad: SLOs, alarmas y dashboard.
#
# Filosofía de alertas: sólo se pagina por SÍNTOMAS que el usuario percibe
# (errores y latencia), no por causas (CPU alta, memoria). Una CPU al 90% con
# latencia normal no es un incidente; es capacidad bien usada.
#
# Cada alarma tiene una severidad explícita:
#   critical -> despierta a alguien (SNS -> PagerDuty)
#   warning  -> notifica en horario laboral (SNS -> Slack)

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

# --- Topics SNS ---

resource "aws_sns_topic" "critical" {
  name              = "${var.name_prefix}-alerts-critical"
  kms_master_key_id = var.kms_key_id

  tags = merge(var.tags, { Severity = "critical" })
}

resource "aws_sns_topic" "warning" {
  name              = "${var.name_prefix}-alerts-warning"
  kms_master_key_id = var.kms_key_id

  tags = merge(var.tags, { Severity = "warning" })
}

resource "aws_sns_topic_subscription" "critical_email" {
  for_each = toset(var.critical_alert_emails)

  topic_arn = aws_sns_topic.critical.arn
  protocol  = "email"
  endpoint  = each.value
}

resource "aws_sns_topic_subscription" "warning_email" {
  for_each = toset(var.warning_alert_emails)

  topic_arn = aws_sns_topic.warning.arn
  protocol  = "email"
  endpoint  = each.value
}

# =====================================================================
# SLI 1 — Disponibilidad: proporción de requests que no fallan por
#          nuestra culpa (5xx). SLO: 99.9% en 30 días.
#          Error budget: 43 minutos de fallas al mes.
# =====================================================================

resource "aws_cloudwatch_metric_alarm" "error_rate_fast_burn" {
  alarm_name        = "${var.name_prefix}-slo-error-budget-fast-burn"
  alarm_description = <<-DESC
    CRÍTICO. La tasa de errores 5xx está consumiendo el error budget mensual
    14.4 veces más rápido de lo sostenible. A este ritmo el budget de 30 días
    se agota en ~2 días.

    Runbook: ${var.runbook_base_url}/error-budget-fast-burn
  DESC

  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 2
  datapoints_to_alarm = 2
  threshold           = 1.44 # 14.4 x 0.1% de budget
  treat_missing_data  = "notBreaching"

  metric_query {
    id          = "error_rate"
    expression  = "(errors_5xx / MAX([requests, 1])) * 100"
    label       = "Tasa de error 5xx (%)"
    return_data = true
  }

  metric_query {
    id = "errors_5xx"

    metric {
      metric_name = "HTTPCode_Target_5XX_Count"
      namespace   = "AWS/ApplicationELB"
      period      = 300
      stat        = "Sum"
      dimensions  = { LoadBalancer = var.alb_arn_suffix }
    }
  }

  metric_query {
    id = "requests"

    metric {
      metric_name = "RequestCount"
      namespace   = "AWS/ApplicationELB"
      period      = 300
      stat        = "Sum"
      dimensions  = { LoadBalancer = var.alb_arn_suffix }
    }
  }

  alarm_actions = [aws_sns_topic.critical.arn]
  ok_actions    = [aws_sns_topic.critical.arn]

  tags = merge(var.tags, { Severity = "critical", SLI = "availability" })
}

resource "aws_cloudwatch_metric_alarm" "error_rate_slow_burn" {
  alarm_name        = "${var.name_prefix}-slo-error-budget-slow-burn"
  alarm_description = <<-DESC
    WARNING. Consumo sostenido del error budget a 6x el ritmo aceptable.
    No es urgente pero requiere investigación en horario laboral.

    Runbook: ${var.runbook_base_url}/error-budget-slow-burn
  DESC

  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 6
  datapoints_to_alarm = 5
  threshold           = 0.6
  treat_missing_data  = "notBreaching"

  metric_query {
    id          = "error_rate"
    expression  = "(errors_5xx / MAX([requests, 1])) * 100"
    label       = "Tasa de error 5xx (%)"
    return_data = true
  }

  metric_query {
    id = "errors_5xx"

    metric {
      metric_name = "HTTPCode_Target_5XX_Count"
      namespace   = "AWS/ApplicationELB"
      period      = 300
      stat        = "Sum"
      dimensions  = { LoadBalancer = var.alb_arn_suffix }
    }
  }

  metric_query {
    id = "requests"

    metric {
      metric_name = "RequestCount"
      namespace   = "AWS/ApplicationELB"
      period      = 300
      stat        = "Sum"
      dimensions  = { LoadBalancer = var.alb_arn_suffix }
    }
  }

  alarm_actions = [aws_sns_topic.warning.arn]

  tags = merge(var.tags, { Severity = "warning", SLI = "availability" })
}

# =====================================================================
# SLI 2 — Latencia: p99 de las requests servidas.
#          SLO: p99 < 300ms.
# =====================================================================

resource "aws_cloudwatch_metric_alarm" "latency_p99" {
  alarm_name        = "${var.name_prefix}-slo-latency-p99"
  alarm_description = <<-DESC
    CRÍTICO. El p99 de latencia superó los ${var.latency_p99_threshold_seconds}s
    durante 3 períodos consecutivos.

    Causas frecuentes: réplica de lectura saturada, cache frío tras un deploy,
    o una query sin índice introducida por un cambio reciente.

    Runbook: ${var.runbook_base_url}/high-latency
  DESC

  namespace           = "AWS/ApplicationELB"
  metric_name         = "TargetResponseTime"
  extended_statistic  = "p99"
  period              = 300
  evaluation_periods  = 3
  datapoints_to_alarm = 3
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.latency_p99_threshold_seconds
  treat_missing_data  = "notBreaching"

  dimensions = { LoadBalancer = var.alb_arn_suffix }

  alarm_actions = [aws_sns_topic.critical.arn]
  ok_actions    = [aws_sns_topic.critical.arn]

  tags = merge(var.tags, { Severity = "critical", SLI = "latency" })
}

resource "aws_cloudwatch_metric_alarm" "latency_p50_warning" {
  alarm_name        = "${var.name_prefix}-latency-p50-degraded"
  alarm_description = "WARNING. La latencia mediana se duplicó respecto de lo normal."

  namespace           = "AWS/ApplicationELB"
  metric_name         = "TargetResponseTime"
  extended_statistic  = "p50"
  period              = 300
  evaluation_periods  = 3
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0.1
  treat_missing_data  = "notBreaching"

  dimensions = { LoadBalancer = var.alb_arn_suffix }

  alarm_actions = [aws_sns_topic.warning.arn]

  tags = merge(var.tags, { Severity = "warning", SLI = "latency" })
}

# =====================================================================
# Salud de capacidad — no son SLIs, pero predicen su violación.
# =====================================================================

resource "aws_cloudwatch_metric_alarm" "no_healthy_hosts" {
  alarm_name        = "${var.name_prefix}-no-healthy-targets"
  alarm_description = <<-DESC
    CRÍTICO. No hay targets sanos detrás del ALB: la API está caída.

    Runbook: ${var.runbook_base_url}/no-healthy-targets
  DESC

  namespace           = "AWS/ApplicationELB"
  metric_name         = "HealthyHostCount"
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 2
  datapoints_to_alarm = 2
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching" # sin datos acá es la peor señal posible

  dimensions = {
    LoadBalancer = var.alb_arn_suffix
    TargetGroup  = var.target_group_arn_suffix
  }

  alarm_actions = [aws_sns_topic.critical.arn]
  ok_actions    = [aws_sns_topic.critical.arn]

  tags = merge(var.tags, { Severity = "critical" })
}

resource "aws_cloudwatch_metric_alarm" "low_healthy_hosts" {
  alarm_name        = "${var.name_prefix}-degraded-capacity"
  alarm_description = "WARNING. Menos targets sanos que el mínimo esperado por AZ."

  namespace           = "AWS/ApplicationELB"
  metric_name         = "HealthyHostCount"
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 2
  comparison_operator = "LessThanThreshold"
  threshold           = var.min_healthy_hosts
  treat_missing_data  = "breaching"

  dimensions = {
    LoadBalancer = var.alb_arn_suffix
    TargetGroup  = var.target_group_arn_suffix
  }

  alarm_actions = [aws_sns_topic.warning.arn]

  tags = merge(var.tags, { Severity = "warning" })
}

resource "aws_cloudwatch_metric_alarm" "autoscaling_at_ceiling" {
  alarm_name        = "${var.name_prefix}-autoscaling-at-max"
  alarm_description = <<-DESC
    WARNING. El servicio está corriendo al máximo de capacidad configurada.
    Si el tráfico sigue subiendo no hay margen para escalar: revisar si hay
    que elevar max_capacity o si se trata de un patrón anómalo.
  DESC

  namespace           = "ECS/ContainerInsights"
  metric_name         = "RunningTaskCount"
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 2
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = var.max_capacity * 0.9
  treat_missing_data  = "notBreaching"

  dimensions = {
    ClusterName = var.cluster_name
    ServiceName = var.service_name
  }

  alarm_actions = [aws_sns_topic.warning.arn]

  tags = merge(var.tags, { Severity = "warning" })
}

# --- Base de datos ---

resource "aws_cloudwatch_metric_alarm" "db_cpu" {
  alarm_name        = "${var.name_prefix}-db-cpu-high"
  alarm_description = "WARNING. CPU del primary sostenida por encima del 80%."

  namespace           = "AWS/RDS"
  metric_name         = "CPUUtilization"
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  comparison_operator = "GreaterThanThreshold"
  threshold           = 80

  dimensions = { DBInstanceIdentifier = var.db_instance_id }

  alarm_actions = [aws_sns_topic.warning.arn]

  tags = merge(var.tags, { Severity = "warning" })
}

resource "aws_cloudwatch_metric_alarm" "db_connections" {
  alarm_name        = "${var.name_prefix}-db-connections-high"
  alarm_description = <<-DESC
    CRÍTICO. El número de conexiones se acerca al máximo de la instancia.
    Agotar el pool provoca errores en cascada.

    Verificar: cantidad de tasks x workers x pool_size. Ver docs/CAPACITY.md.
    Runbook: ${var.runbook_base_url}/db-connections
  DESC

  namespace           = "AWS/RDS"
  metric_name         = "DatabaseConnections"
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.db_max_connections * 0.8

  dimensions = { DBInstanceIdentifier = var.db_instance_id }

  alarm_actions = [aws_sns_topic.critical.arn]

  tags = merge(var.tags, { Severity = "critical" })
}

resource "aws_cloudwatch_metric_alarm" "db_replica_lag" {
  count = var.replica_instance_id != null ? 1 : 0

  alarm_name        = "${var.name_prefix}-db-replica-lag"
  alarm_description = <<-DESC
    WARNING. El lag de la réplica supera los ${var.replica_lag_threshold_seconds}s.
    Las lecturas están devolviendo datos desactualizados: un deploy recién
    registrado puede no aparecer en las consultas.
  DESC

  namespace           = "AWS/RDS"
  metric_name         = "ReplicaLag"
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.replica_lag_threshold_seconds

  dimensions = { DBInstanceIdentifier = var.replica_instance_id }

  alarm_actions = [aws_sns_topic.warning.arn]

  tags = merge(var.tags, { Severity = "warning" })
}

resource "aws_cloudwatch_metric_alarm" "db_storage" {
  alarm_name        = "${var.name_prefix}-db-storage-low"
  alarm_description = "WARNING. Espacio libre en la base por debajo del umbral."

  namespace           = "AWS/RDS"
  metric_name         = "FreeStorageSpace"
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 2
  comparison_operator = "LessThanThreshold"
  threshold           = 10737418240 # 10 GiB

  dimensions = { DBInstanceIdentifier = var.db_instance_id }

  alarm_actions = [aws_sns_topic.warning.arn]

  tags = merge(var.tags, { Severity = "warning" })
}

# --- Job de precómputo ---
#
# Que el job falle en silencio es peligroso: la API seguiría respondiendo,
# pero con datos históricos cada vez más viejos.

resource "aws_cloudwatch_log_metric_filter" "precompute_failure" {
  name           = "${var.name_prefix}-precompute-failures"
  log_group_name = var.job_log_group_name
  pattern        = "{ $.level = \"ERROR\" }"

  metric_transformation {
    name          = "PrecomputeErrors"
    namespace     = "InfraMetricsAPI"
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "precompute_failure" {
  alarm_name        = "${var.name_prefix}-precompute-job-failed"
  alarm_description = <<-DESC
    WARNING. El job de precómputo de ventanas registró errores.
    La API sigue respondiendo (calcula al vuelo), pero con mayor latencia y
    carga sobre la base. Revisar antes de que se acumulen días sin precomputar.

    Runbook: ${var.runbook_base_url}/precompute-failed
  DESC

  namespace           = "InfraMetricsAPI"
  metric_name         = "PrecomputeErrors"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"

  alarm_actions = [aws_sns_topic.warning.arn]

  tags = merge(var.tags, { Severity = "warning" })
}

# --- Errores de aplicación ---

resource "aws_cloudwatch_log_metric_filter" "app_errors" {
  name           = "${var.name_prefix}-app-errors"
  log_group_name = var.app_log_group_name
  pattern        = "{ $.level = \"ERROR\" }"

  metric_transformation {
    name          = "ApplicationErrors"
    namespace     = "InfraMetricsAPI"
    value         = "1"
    default_value = "0"
  }
}

# --- Dashboard ---

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = var.name_prefix

  dashboard_body = jsonencode({
    widgets = [
      {
        type = "text"
        x    = 0, y = 0, width = 24, height = 2
        properties = {
          markdown = <<-MD
            # ${var.name_prefix} — Panel operativo
            **SLO disponibilidad**: 99.9% mensual · **SLO latencia**: p99 < ${var.latency_p99_threshold_seconds * 1000}ms
            Runbooks: ${var.runbook_base_url}
          MD
        }
      },
      {
        type = "metric"
        x    = 0, y = 2, width = 12, height = 6
        properties = {
          title  = "Tráfico y errores"
          region = var.region
          period = 60
          stacked = false
          metrics = [
            ["AWS/ApplicationELB", "RequestCount", "LoadBalancer", var.alb_arn_suffix, { stat = "Sum", label = "Requests" }],
            [".", "HTTPCode_Target_5XX_Count", ".", ".", { stat = "Sum", label = "5xx", color = "#d62728" }],
            [".", "HTTPCode_Target_4XX_Count", ".", ".", { stat = "Sum", label = "4xx", color = "#ff7f0e" }],
          ]
        }
      },
      {
        type = "metric"
        x    = 12, y = 2, width = 12, height = 6
        properties = {
          title  = "Latencia (SLI)"
          region = var.region
          period = 60
          metrics = [
            ["AWS/ApplicationELB", "TargetResponseTime", "LoadBalancer", var.alb_arn_suffix, { stat = "p50", label = "p50" }],
            ["...", { stat = "p95", label = "p95" }],
            ["...", { stat = "p99", label = "p99", color = "#d62728" }],
          ]
          annotations = {
            horizontal = [{
              label = "SLO p99"
              value = var.latency_p99_threshold_seconds
              color = "#d62728"
            }]
          }
        }
      },
      {
        type = "metric"
        x    = 0, y = 8, width = 12, height = 6
        properties = {
          title  = "Capacidad de cómputo"
          region = var.region
          period = 60
          metrics = [
            ["ECS/ContainerInsights", "RunningTaskCount", "ClusterName", var.cluster_name, "ServiceName", var.service_name, { stat = "Average", label = "Tasks corriendo" }],
            ["AWS/ECS", "CPUUtilization", "ClusterName", var.cluster_name, "ServiceName", var.service_name, { stat = "Average", label = "CPU %", yAxis = "right" }],
            [".", "MemoryUtilization", ".", ".", ".", ".", { stat = "Average", label = "Memoria %", yAxis = "right" }],
          ]
        }
      },
      {
        type = "metric"
        x    = 12, y = 8, width = 12, height = 6
        properties = {
          title  = "Base de datos"
          region = var.region
          period = 60
          metrics = [
            ["AWS/RDS", "CPUUtilization", "DBInstanceIdentifier", var.db_instance_id, { stat = "Average", label = "CPU primary %" }],
            [".", "DatabaseConnections", ".", ".", { stat = "Maximum", label = "Conexiones", yAxis = "right" }],
            [".", "ReadLatency", ".", ".", { stat = "Average", label = "Latencia lectura" }],
          ]
        }
      },
      {
        type = "log"
        x    = 0, y = 14, width = 24, height = 6
        properties = {
          title  = "Errores recientes"
          region = var.region
          query  = <<-Q
            SOURCE '${var.app_log_group_name}'
            | fields @timestamp, level, message, trace_id, path, status_code
            | filter level = "ERROR"
            | sort @timestamp desc
            | limit 50
          Q
        }
      },
    ]
  })
}
