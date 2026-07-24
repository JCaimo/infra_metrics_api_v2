variable "project_name" {
  type    = string
  default = "inframetrics"
}

variable "environment" {
  type    = string
  default = "demo"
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

# 2 AZs en demo: suficiente para alta disponibilidad, menos endpoints.
variable "az_count" {
  type    = number
  default = 2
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
  default     = 2
}

variable "min_capacity" {
  description = "Piso de tasks. En demo: 2, uno por AZ."
  type        = number
  default     = 2
}

variable "max_capacity" {
  description = "Techo. En demo se limita para acotar el gasto."
  type        = number
  default     = 4
}

variable "target_requests_per_task" {
  description = "Requests/min por target. 70% de la capacidad medida por task."
  type        = number
  default     = 42000
}

# ECS (rolling con circuit breaker) simplifica el primer deploy.
# Cambiar a CODE_DEPLOY para demostrar blue/green.
variable "deployment_controller" {
  type    = string
  default = "ECS"
}

# --- Base de datos ---

variable "db_username" {
  type    = string
  default = "infra_admin"
}

variable "db_instance_class" {
  description = "En demo: la instancia mas chica con free tier."
  type        = string
  default     = "db.t4g.micro"
}

variable "db_replica_instance_class" {
  type    = string
  default = "db.t4g.micro"
}

variable "db_allocated_storage" {
  type    = number
  default = 20
}

# Sin replica en demo: la app usa el primary y funciona igual.
variable "db_read_replica_count" {
  type    = number
  default = 0
}

variable "db_max_connections" {
  description = "max_connections real de db.r6g.xlarge."
  type        = number
  default     = 3604
}

# --- Cache ---

variable "cache_node_type" {
  type    = string
  default = "cache.t4g.micro"
}

# Sin replica de cache en demo.
variable "cache_replicas" {
  type    = number
  default = 0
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

# El WAF cobra por request. En demo queda activo porque el volumen es
# despreciable y demuestra la capa de seguridad.
variable "waf_enabled" {
  type    = bool
  default = true
}

variable "waf_rate_limit" {
  type    = number
  default = 20000
}

# false para que terraform destroy funcione sin pasos manuales.
variable "deletion_protection" {
  type    = bool
  default = false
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

# Multi-AZ duplica el costo de RDS. En demo se apaga; en prod es obligatorio.
variable "db_multi_az" {
  type    = bool
  default = false
}
