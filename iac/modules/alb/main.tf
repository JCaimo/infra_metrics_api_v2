# Application Load Balancer + WAF + blue/green.
#
# Dos target groups (blue y green) para que CodeDeploy pueda desviar tráfico
# entre versiones sin downtime y con rollback instantáneo.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

resource "aws_lb" "main" {
  name_prefix        = substr(var.name_prefix, 0, 6)
  internal           = false
  load_balancer_type = "application"
  security_groups    = [var.security_group_id]
  subnets            = var.public_subnet_ids

  enable_deletion_protection = var.deletion_protection
  enable_http2               = true
  idle_timeout               = 60

  # Desincroniza el parsing de requests ambiguas: mitiga request smuggling.
  desync_mitigation_mode = "strictest"
  drop_invalid_header_fields = true

  dynamic "access_logs" {
    for_each = var.access_logs_bucket != null ? [1] : []
    content {
      bucket  = var.access_logs_bucket
      prefix  = var.name_prefix
      enabled = true
    }
  }

  tags = merge(var.tags, { Name = "${var.name_prefix}-alb" })
}

# --- Target groups (blue / green) ---

locals {
  target_groups = toset(["blue", "green"])
}

resource "aws_lb_target_group" "app" {
  for_each = local.target_groups

  name_prefix = substr("${var.name_prefix}${each.key}", 0, 6)
  port        = var.app_port
  protocol    = "HTTP"
  vpc_id      = var.vpc_id
  target_type = "ip" # requerido por Fargate con awsvpc

  # El health check apunta a /health/ready, NO a /health/live.
  # readiness saca la task de rotación si no puede servir (DB caída) pero
  # deja que ECS la mantenga viva; liveness mataría la task.
  health_check {
    enabled             = true
    path                = var.health_check_path
    protocol            = "HTTP"
    matcher             = "200"
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }

  # Ventana para que las requests en vuelo terminen antes de matar la task.
  deregistration_delay = 30

  stickiness {
    enabled = false # la API es stateless: no hay razón para pegar sesiones
    type    = "lb_cookie"
  }

  tags = merge(var.tags, { Name = "${var.name_prefix}-tg-${each.key}" })

  lifecycle { create_before_destroy = true }
}

# --- Listeners ---
#
# El módulo soporta dos modos:
#
#   CON certificado (certificate_arn != null)  -> PRODUCCIÓN
#     :80   redirige a HTTPS
#     :443  produccion  (TLS 1.3)
#     :8443 test blue/green
#
#   SIN certificado (certificate_arn == null)  -> SOLO DEMO
#     :80   produccion  (sin cifrar)
#     :8080 test blue/green
#
# El modo sin TLS existe para poder desplegar una demo sin dominio propio.
# NO es apto para producción: el tráfico viaja en claro, incluidas las API
# keys en el header X-API-Key. La variable se llama allow_insecure_http a
# propósito, para que quien la active sepa lo que está haciendo.

locals {
  tls_enabled = var.certificate_arn != null
}

# --- Modo con TLS ---

resource "aws_lb_listener" "http_redirect" {
  count = local.tls_enabled ? 1 : 0

  load_balancer_arn = aws_lb.main.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "redirect"

    redirect {
      port        = "443"
      protocol    = "HTTPS"
      status_code = "HTTP_301"
    }
  }

  tags = var.tags
}

resource "aws_lb_listener" "https" {
  count = local.tls_enabled ? 1 : 0

  load_balancer_arn = aws_lb.main.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app["blue"].arn
  }

  tags = var.tags

  lifecycle {
    # CodeDeploy cambia el target group durante los deploys blue/green.
    # Terraform no debe revertirlo en el próximo apply.
    ignore_changes = [default_action]
  }
}

# Listener de test: permite validar la versión "green" antes de mandarle
# tráfico real de producción.
resource "aws_lb_listener" "test_https" {
  count = local.tls_enabled ? 1 : 0

  load_balancer_arn = aws_lb.main.arn
  port              = 8443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app["green"].arn
  }

  tags = var.tags

  lifecycle { ignore_changes = [default_action] }
}

# --- Modo sin TLS (solo demo) ---

resource "aws_lb_listener" "http_plain" {
  count = local.tls_enabled ? 0 : 1

  load_balancer_arn = aws_lb.main.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app["blue"].arn
  }

  tags = merge(var.tags, { InsecureTransport = "true" })

  lifecycle { ignore_changes = [default_action] }
}

resource "aws_lb_listener" "test_http" {
  count = local.tls_enabled ? 0 : 1

  load_balancer_arn = aws_lb.main.arn
  port              = 8080
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app["green"].arn
  }

  tags = merge(var.tags, { InsecureTransport = "true" })

  lifecycle { ignore_changes = [default_action] }
}

# --- WAF ---

resource "aws_wafv2_web_acl" "main" {
  count = var.waf_enabled ? 1 : 0

  name  = "${var.name_prefix}-waf"
  scope = "REGIONAL"

  default_action {
    allow {}
  }

  # Rate limit por IP: la primera línea de defensa contra abuso, antes de que
  # el tráfico llegue a la aplicación. El rate limit por API key vive en la app.
  rule {
    name     = "RateLimitPorIP"
    priority = 1

    action {
      block {}
    }

    statement {
      rate_based_statement {
        limit              = var.waf_rate_limit
        aggregate_key_type = "IP"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-rate-limit"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "AWSManagedCommonRuleSet"
    priority = 2

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesCommonRuleSet"
        vendor_name = "AWS"

        # Nuestros POST llevan cuerpos JSON legítimos que pueden superar el
        # umbral por defecto de esta regla.
        rule_action_override {
          name = "SizeRestrictions_BODY"
          action_to_use {
            count {}
          }
        }
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-common"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "AWSManagedKnownBadInputs"
    priority = 3

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesKnownBadInputsRuleSet"
        vendor_name = "AWS"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-bad-inputs"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "AWSManagedSQLi"
    priority = 4

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesSQLiRuleSet"
        vendor_name = "AWS"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-sqli"
      sampled_requests_enabled   = true
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "${var.name_prefix}-waf"
    sampled_requests_enabled   = true
  }

  tags = var.tags
}

resource "aws_wafv2_web_acl_association" "main" {
  count = var.waf_enabled ? 1 : 0

  resource_arn = aws_lb.main.arn
  web_acl_arn  = aws_wafv2_web_acl.main[0].arn
}
