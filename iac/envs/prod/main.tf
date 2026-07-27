# Ambiente de producción: composición de los módulos.

terraform {
  required_version = ">= 1.6"

  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 5.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }

  # State remoto con locking. Sin esto, dos pipelines concurrentes corrompen
  # el state. Descomentar tras crear el bucket y la tabla (ver bootstrap/).
  # backend "s3" {
  #   bucket         = "mi-org-terraform-state"
  #   key            = "infra-metrics-api/prod/terraform.tfstate"
  #   region         = "us-east-1"
  #   encrypt        = true
  #   dynamodb_table = "terraform-locks"
  # }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = local.tags
  }
}

locals {
  name_prefix = "${var.project_name}-${var.environment}"

  tags = {
    Project     = var.project_name
    Environment = var.environment
    ManagedBy   = "terraform"
    Owner       = var.owner
    CostCenter  = var.cost_center
  }
}

module "network" {
  source = "../../modules/network"

  name_prefix = local.name_prefix
  region      = var.region
  vpc_cidr    = var.vpc_cidr
  az_count    = var.az_count
  tags        = local.tags
}

module "security" {
  source = "../../modules/security"

  name_prefix = local.name_prefix
  region      = var.region
  vpc_id      = module.network.vpc_id
  vpc_cidr    = module.network.vpc_cidr
  app_port    = var.app_port
  db_username = var.db_username
  tags        = local.tags
}

module "rds" {
  source = "../../modules/rds"

  name_prefix       = local.name_prefix
  subnet_ids        = module.network.database_subnet_ids
  security_group_id = module.security.database_security_group_id
  kms_key_arn       = module.security.kms_key_arn

  instance_class         = var.db_instance_class
  replica_instance_class = var.db_replica_instance_class
  allocated_storage      = var.db_allocated_storage
  db_username            = var.db_username
  db_password            = module.security.db_password

  multi_az           = true
  read_replica_count = var.db_read_replica_count

  backup_retention_days = 7
  deletion_protection   = var.deletion_protection
  skip_final_snapshot   = !var.deletion_protection

  tags = local.tags
}

module "alb" {
  source = "../../modules/alb"

  name_prefix       = local.name_prefix
  vpc_id            = module.network.vpc_id
  public_subnet_ids = module.network.public_subnet_ids
  security_group_id = module.security.alb_security_group_id
  certificate_arn   = var.certificate_arn
  app_port          = var.app_port

  health_check_path   = "/health/ready"
  deletion_protection = var.deletion_protection

  waf_enabled    = var.waf_enabled
  waf_rate_limit = var.waf_rate_limit

  tags = local.tags
}

module "ecs" {
  source = "../../modules/ecs"

  name_prefix = local.name_prefix
  region      = var.region
  environment = var.environment

  private_subnet_ids      = module.network.private_subnet_ids
  ecs_security_group_id   = module.security.ecs_security_group_id
  cache_security_group_id = module.security.cache_security_group_id

  execution_role_arn = module.security.execution_role_arn
  task_role_arn      = module.security.task_role_arn
  kms_key_arn        = module.security.kms_key_arn

  blue_target_group_arn        = module.alb.blue_target_group_arn
  blue_target_group_arn_suffix = module.alb.blue_target_group_arn_suffix
  alb_arn_suffix               = module.alb.alb_arn_suffix

  db_endpoint      = module.rds.primary_endpoint
  db_read_endpoint = try(module.rds.replica_endpoints[0], module.rds.primary_endpoint)
  db_name          = module.rds.database_name
  db_username      = var.db_username

  db_secret_arn       = module.security.db_secret_arn
  api_keys_secret_arn = module.security.api_keys_secret_arn

  image_tag        = var.image_tag
  app_port         = var.app_port
  task_cpu         = var.task_cpu
  task_memory      = var.task_memory
  workers_per_task = var.workers_per_task

  desired_count            = var.desired_count
  min_capacity             = var.min_capacity
  max_capacity             = var.max_capacity
  target_requests_per_task = var.target_requests_per_task

  cache_node_type = var.cache_node_type
  cache_replicas  = var.cache_replicas

  deployment_controller = var.deployment_controller

  tags = local.tags
}

module "observability" {
  source = "../../modules/observability"

  name_prefix = local.name_prefix
  region      = var.region

  alb_arn_suffix          = module.alb.alb_arn_suffix
  target_group_arn_suffix = module.alb.blue_target_group_arn_suffix

  cluster_name = module.ecs.cluster_name
  service_name = module.ecs.service_name
  max_capacity = var.max_capacity

  db_instance_id      = module.rds.primary_identifier
  replica_instance_id = try(module.rds.replica_identifiers[0], null)
  db_max_connections  = var.db_max_connections

  app_log_group_name = module.ecs.log_group_name
  job_log_group_name = module.ecs.job_log_group_name

  kms_key_id = module.security.kms_key_id

  latency_p99_threshold_seconds = var.latency_p99_slo_seconds
  min_healthy_hosts             = var.min_capacity

  critical_alert_emails = var.critical_alert_emails
  warning_alert_emails  = var.warning_alert_emails
  runbook_base_url      = var.runbook_base_url

  tags = local.tags
}

module "cloudfront" {
  source = "../../modules/cloudfront"

  name_prefix        = local.name_prefix
  origin_domain_name = module.alb.alb_dns_name

  # Si hay certificado propio en el ALB, CloudFront tambien habla HTTPS con
  # el origen. Sin certificado (demo), habla HTTP puertas adentro — el
  # tramo publico sigue siendo HTTPS via el certificado por defecto de
  # CloudFront.
  origin_protocol_policy = module.alb.tls_enabled ? "https-only" : "http-only"

  edge_cache_ttl_seconds = 60
  price_class            = "PriceClass_100"

  tags = local.tags
}

module "codedeploy" {
  source = "../../modules/codedeploy"

  name_prefix = local.name_prefix
  region      = var.region

  cluster_name = module.ecs.cluster_name
  service_name = module.ecs.service_name

  prod_listener_arn       = module.alb.prod_listener_arn
  test_listener_arn       = module.alb.test_listener_arn
  blue_target_group_name  = module.alb.blue_target_group_name
  green_target_group_name = module.alb.green_target_group_name

  deployment_config        = var.deployment_config
  termination_wait_minutes = var.termination_wait_minutes

  # Si cualquiera de estas alarmas se dispara durante el deploy,
  # CodeDeploy aborta y revierte automáticamente.
  alarm_names = [
    "${local.name_prefix}-slo-error-budget-fast-burn",
    "${local.name_prefix}-slo-latency-p99",
    "${local.name_prefix}-no-healthy-targets",
  ]

  create_github_oidc_role = var.create_github_oidc_role
  github_repository       = var.github_repository

  passable_role_arns = [
    module.security.execution_role_arn,
    module.security.task_role_arn,
  ]

  readable_secret_arns = [
    module.security.api_keys_secret_arn,
  ]

  tags = local.tags

  depends_on = [module.observability]
}
