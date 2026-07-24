variable "project_name" {
  type    = string
  default = "inframetrics"
}

variable "environment" {
  type    = string
  default = "prod"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "owner" {
  type    = string
  default = "platform-team"
}

variable "cost_center" {
  type    = string
  default = "engineering"
}

# --- Red ---

variable "vpc_cidr" {
  type    = string
  default = "10.0.0.0/16"
}

variable "az_count" {
  type    = number
  default = 3
}

# --- Aplicación ---

variable "app_port" {
  type    = number
  default = 8000
}

variable "image_tag" {
  description = "Tag de la imagen a desplegar. El pipeline lo pisa con el SHA del commit."
  type        = string
  default     = "latest"
}

variable "task_cpu" {
  type    = number
  default = 1024
}

variable "task_memory" {
  type    = number
  default = 2048
}

variable "workers_per_task" {
  type    = number
  default = 2
}

variable "desired_count" {
  description = "Tasks iniciales. Ver docs/CAPACITY.md."
  type        = number
  default     = 21
}

variable "min_capacity" {
  description = "Piso de tasks: sostiene 10k RPS aun perdiendo una AZ completa."
  type        = number
  default     = 21
}

variable "max_capacity" {
  description = "Techo: limitado por max_connections de RDS, no por costo."
  type        = number
  default     = 63
}

variable "target_requests_per_task" {
  description = "Requests/min por target. 70% de la capacidad medida por task."
  type        = number
  default     = 42000
}

variable "deployment_controller" {
  type    = string
  default = "CODE_DEPLOY"
}

# --- Base de datos ---

variable "db_username" {
  type    = string
  default = "infra_admin"
}

variable "db_instance_class" {
  description = "xlarge por max_connections (3604), no por CPU."
  type        = string
  default     = "db.r6g.xlarge"
}

variable "db_replica_instance_class" {
  type    = string
  default = "db.r6g.xlarge"
}

variable "db_allocated_storage" {
  type    = number
  default = 100
}

variable "db_read_replica_count" {
  type    = number
  default = 1
}

variable "db_max_connections" {
  description = "max_connections real de db.r6g.xlarge."
  type        = number
  default     = 3604
}

# --- Cache ---

variable "cache_node_type" {
  type    = string
  default = "cache.r7g.large"
}

variable "cache_replicas" {
  type    = number
  default = 1
}

# --- Seguridad ---

variable "certificate_arn" {
  description = <<-DESC
    ARN del certificado de ACM para HTTPS.

    Si se deja en null, el ALB expone HTTP sin cifrar. Ese modo existe solo
    para una demo sin dominio propio y NO es apto para produccion: las API
    keys viajarian en claro.
  DESC
  type        = string
  default     = null
}

variable "waf_enabled" {
  type    = bool
  default = true
}

variable "waf_rate_limit" {
  type    = number
  default = 20000
}

variable "deletion_protection" {
  type    = bool
  default = true
}

# --- Observabilidad ---

variable "latency_p99_slo_seconds" {
  type    = number
  default = 0.3
}

variable "critical_alert_emails" {
  type    = list(string)
  default = []
}

variable "warning_alert_emails" {
  type    = list(string)
  default = []
}

variable "runbook_base_url" {
  type    = string
  default = "https://wiki.internal/runbooks/infra-metrics-api"
}

# --- Deployment ---

variable "deployment_config" {
  description = "Estrategia de CodeDeploy para desviar el tráfico"
  type        = string
  default     = "CodeDeployDefault.ECSCanary10Percent5Minutes"
}

variable "termination_wait_minutes" {
  description = "Minutos que la versión anterior sigue viva tras el switch"
  type        = number
  default     = 15
}

variable "create_github_oidc_role" {
  type    = bool
  default = true
}

variable "github_repository" {
  type    = string
  default = "mi-org/infra-metrics-api"
}
