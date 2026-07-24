variable "name_prefix" { type = string }
variable "region" { type = string }

variable "alb_arn_suffix" { type = string }
variable "target_group_arn_suffix" { type = string }

variable "cluster_name" { type = string }
variable "service_name" { type = string }
variable "max_capacity" { type = number }

variable "db_instance_id" { type = string }

variable "replica_instance_id" {
  type    = string
  default = null
}

variable "db_max_connections" {
  description = "max_connections de la instancia RDS. Depende del tipo."
  type        = number
  default     = 340
}

variable "app_log_group_name" { type = string }
variable "job_log_group_name" { type = string }

variable "kms_key_id" {
  type    = string
  default = null
}

variable "latency_p99_threshold_seconds" {
  type    = number
  default = 0.3
}

variable "replica_lag_threshold_seconds" {
  type    = number
  default = 30
}

variable "min_healthy_hosts" {
  type    = number
  default = 3
}

variable "runbook_base_url" {
  type    = string
  default = "https://wiki.internal/runbooks/infra-metrics-api"
}

variable "critical_alert_emails" {
  type    = list(string)
  default = []
}

variable "warning_alert_emails" {
  type    = list(string)
  default = []
}

variable "tags" {
  type    = map(string)
  default = {}
}
