# CodeDeploy para deployments blue/green sobre ECS.
#
# El valor real de esta pieza no es el deploy sin downtime: es el rollback.
# Con blue/green la versión anterior sigue viva y registrada durante la ventana
# de terminación, así que revertir es re-apuntar el listener del ALB. Eso son
# segundos. Con un rolling update habría que redesplegar la imagen vieja, y eso
# son varios minutos con el servicio degradado mientras tanto.
#
# Las alarmas conectadas acá disparan el rollback AUTOMÁTICO: si la tasa de
# errores o la latencia se disparan durante el deploy, CodeDeploy revierte solo,
# sin intervención humana. Eso es lo que responde al "no quiero sorpresas a las 3am".

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

resource "aws_codedeploy_app" "main" {
  name             = var.name_prefix
  compute_platform = "ECS"

  tags = var.tags
}

resource "aws_codedeploy_deployment_group" "main" {
  app_name               = aws_codedeploy_app.main.name
  deployment_group_name  = "${var.name_prefix}-dg"
  service_role_arn       = aws_iam_role.codedeploy.arn
  deployment_config_name = var.deployment_config

  ecs_service {
    cluster_name = var.cluster_name
    service_name = var.service_name
  }

  deployment_style {
    deployment_type   = "BLUE_GREEN"
    deployment_option = "WITH_TRAFFIC_CONTROL"
  }

  blue_green_deployment_config {
    deployment_ready_option {
      # CONTINUE_DEPLOYMENT: una vez que green está sano, el tráfico se
      # desvía automáticamente. La alternativa (STOP_DEPLOYMENT) requiere
      # aprobación manual; la dejamos para cambios de alto riesgo vía
      # el input del pipeline.
      action_on_timeout = var.wait_for_approval ? "STOP_DEPLOYMENT" : "CONTINUE_DEPLOYMENT"
      wait_time_in_minutes = var.wait_for_approval ? var.approval_timeout_minutes : 0
    }

    terminate_blue_instances_on_deployment_success {
      action = "TERMINATE"

      # LA DECISIÓN MÁS IMPORTANTE DE ESTE MÓDULO.
      # La versión anterior se mantiene viva esta cantidad de minutos después
      # del switch. Durante esa ventana, revertir cuesta segundos.
      # Más tiempo = más seguridad pero se paga doble capacidad.
      termination_wait_time_in_minutes = var.termination_wait_minutes
    }
  }

  load_balancer_info {
    target_group_pair_info {
      prod_traffic_route {
        listener_arns = [var.prod_listener_arn]
      }

      # Listener de test: permite validar green antes de que reciba
      # tráfico real de producción.
      test_traffic_route {
        listener_arns = [var.test_listener_arn]
      }

      target_group { name = var.blue_target_group_name }
      target_group { name = var.green_target_group_name }
    }
  }

  auto_rollback_configuration {
    enabled = true
    events = [
      "DEPLOYMENT_FAILURE",
      "DEPLOYMENT_STOP_ON_ALARM",
      "DEPLOYMENT_STOP_ON_REQUEST",
    ]
  }

  # Alarmas que abortan y revierten el deploy si se disparan durante la ventana.
  dynamic "alarm_configuration" {
    for_each = length(var.alarm_names) > 0 ? [1] : []
    content {
      alarms  = var.alarm_names
      enabled = true

      # Si CloudWatch no tiene datos, NO bloqueamos el deploy. Un servicio
      # con poco tráfico puede no generar datapoints, y bloquear ahí sería
      # una falsa alarma que frena entregas.
      ignore_poll_alarm_failure = true
    }
  }

  tags = var.tags
}

# --- IAM ---

resource "aws_iam_role" "codedeploy" {
  name_prefix = "${var.name_prefix}-codedeploy-"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "codedeploy.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy_attachment" "codedeploy_ecs" {
  role       = aws_iam_role.codedeploy.name
  policy_arn = "arn:aws:iam::aws:policy/AWSCodeDeployRoleForECS"
}

# --- Rol de despliegue para el pipeline (OIDC de GitHub Actions) ---
#
# Sin claves de acceso de larga vida en GitHub. El rol sólo puede ser asumido
# desde este repositorio y desde las ramas indicadas.

data "aws_caller_identity" "current" {}

resource "aws_iam_role" "github_deploy" {
  count = var.create_github_oidc_role ? 1 : 0

  name_prefix = "${var.name_prefix}-gha-deploy-"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Federated = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:oidc-provider/token.actions.githubusercontent.com"
      }
      Action = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
        }
        StringLike = {
          # Restricción al repositorio y las refs permitidas. Sin esto,
          # cualquier repo de GitHub podría asumir el rol.
          "token.actions.githubusercontent.com:sub" = [
            for ref in var.github_allowed_refs :
            "repo:${var.github_repository}:${ref}"
          ]
        }
      }
    }]
  })

  tags = var.tags
}

data "aws_iam_policy_document" "github_deploy" {
  count = var.create_github_oidc_role ? 1 : 0

  statement {
    sid    = "ECRPushYPull"
    effect = "Allow"
    actions = [
      "ecr:GetAuthorizationToken",
      "ecr:BatchCheckLayerAvailability",
      "ecr:GetDownloadUrlForLayer",
      "ecr:BatchGetImage",
      "ecr:InitiateLayerUpload",
      "ecr:UploadLayerPart",
      "ecr:CompleteLayerUpload",
      "ecr:PutImage",
      "ecr:DescribeImages",
      "ecr:DescribeImageScanFindings",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "GestionarDeployments"
    effect = "Allow"
    actions = [
      "codedeploy:CreateDeployment",
      "codedeploy:GetDeployment",
      "codedeploy:GetDeploymentConfig",
      "codedeploy:GetApplicationRevision",
      "codedeploy:RegisterApplicationRevision",
      "codedeploy:StopDeployment",
    ]
    resources = [
      aws_codedeploy_app.main.arn,
      aws_codedeploy_deployment_group.main.arn,
      "arn:aws:codedeploy:${var.region}:${data.aws_caller_identity.current.account_id}:deploymentconfig:*",
    ]
  }

  statement {
    sid    = "GestionarTaskDefinitions"
    effect = "Allow"
    actions = [
      "ecs:DescribeTaskDefinition",
      "ecs:RegisterTaskDefinition",
      "ecs:ListTaskDefinitions",
      "ecs:DescribeServices",
      "ecs:DescribeTasks",
      "ecs:RunTask",
    ]
    resources = ["*"]
  }

  statement {
    sid       = "PasarRolesALasTasks"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = var.passable_role_arns

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ecs-tasks.amazonaws.com"]
    }
  }

  statement {
    sid    = "LeerSecretosParaSmokeTests"
    effect = "Allow"
    actions = [
      "secretsmanager:ListSecrets",
      "secretsmanager:GetSecretValue",
    ]
    resources = var.readable_secret_arns
  }

  statement {
    sid    = "InspeccionarInfraestructura"
    effect = "Allow"
    actions = [
      "ec2:DescribeSubnets",
      "ec2:DescribeSecurityGroups",
      "elasticloadbalancing:DescribeLoadBalancers",
      "elasticloadbalancing:DescribeTargetGroups",
      "cloudwatch:GetMetricStatistics",
      "sts:GetCallerIdentity",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "SnapshotsPreMigracion"
    effect = "Allow"
    actions = [
      "rds:DescribeDBInstances",
      "rds:CreateDBSnapshot",
      "rds:DescribeDBSnapshots",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "github_deploy" {
  count = var.create_github_oidc_role ? 1 : 0

  name_prefix = "${var.name_prefix}-gha-deploy-"
  role        = aws_iam_role.github_deploy[0].id
  policy      = data.aws_iam_policy_document.github_deploy[0].json
}
