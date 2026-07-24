variable "name_prefix" { type = string }
variable "region" { type = string }
variable "environment" { type = string }

variable "private_subnet_ids" { type = list(string) }
variable "ecs_security_group_id" { type = string }
variable "cache_security_group_id" { type = string }

variable "execution_role_arn" { type = string }
variable "task_role_arn" { type = string }
variable "kms_key_arn" { type = string }

variable "log_kms_key_arn" {
  description = "KMS para los log groups. null usa el cifrado por defecto."
  type        = string
  default     = null
}

variable "blue_target_group_arn" { type = string }
variable "blue_target_group_arn_suffix" { type = string }
variable "alb_arn_suffix" { type = string }

variable "db_endpoint" { type = string }
variable "db_read_endpoint" { type = string }
variable "db_name" { type = string }
variable "db_username" { type = string }
variable "db_secret_arn" { type = string }
variable "api_keys_secret_arn" { type = string }

variable "image_tag" {
  type    = string
  default = "latest"
}

variable "app_port" {
  type    = number
  default = 8000
}

variable "task_cpu" {
  description = "Unidades de CPU (1024 = 1 vCPU)"
  type        = number
  default     = 1024
}

variable "task_memory" {
  type    = number
  default = 2048
}

variable "workers_per_task" {
  description = "Workers de gunicorn por task. Ver docs/CAPACITY.md."
  type        = number
  default     = 2
}

variable "desired_count" {
  type    = number
  default = 6
}

variable "min_capacity" {
  type    = number
  default = 6
}

variable "max_capacity" {
  type    = number
  default = 60
}

variable "target_requests_per_task" {
  description = "Requests por task por minuto que dispara el escalado"
  type        = number
  default     = 30000
}

variable "fargate_base_count" {
  description = "Tasks garantizadas en Fargate on-demand"
  type        = number
  default     = 4
}

variable "fargate_weight" {
  type    = number
  default = 1
}

variable "fargate_spot_weight" {
  description = "Peso de Fargate Spot. 0 lo desactiva."
  type        = number
  default     = 0
}

variable "cache_node_type" {
  type    = string
  default = "cache.t4g.small"
}

variable "cache_replicas" {
  type    = number
  default = 1
}

variable "deployment_controller" {
  description = "ECS (rolling con circuit breaker) o CODE_DEPLOY (blue/green)"
  type        = string
  default     = "CODE_DEPLOY"

  validation {
    condition     = contains(["ECS", "CODE_DEPLOY"], var.deployment_controller)
    error_message = "Debe ser ECS o CODE_DEPLOY."
  }
}

variable "enable_execute_command" {
  type    = bool
  default = true
}

variable "container_insights" {
  type    = bool
  default = true
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "log_level" {
  type    = string
  default = "INFO"
}

variable "precompute_schedule" {
  type    = string
  default = "cron(30 0 * * ? *)"
}

variable "tags" {
  type    = map(string)
  default = {}
}
