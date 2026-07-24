variable "name_prefix" { type = string }
variable "subnet_ids" { type = list(string) }
variable "security_group_id" { type = string }
variable "kms_key_arn" { type = string }

variable "engine_version" {
  type    = string
  default = "16.4"
}

variable "instance_class" {
  type    = string
  default = "db.t4g.medium"
}

variable "replica_instance_class" {
  type    = string
  default = "db.t4g.medium"
}

variable "allocated_storage" {
  type    = number
  default = 50
}

variable "max_allocated_storage" {
  description = "Techo del autoscaling de storage. Evita sorpresas de facturación."
  type        = number
  default     = 200
}

variable "database_name" {
  type    = string
  default = "infra_metrics"
}

variable "db_username" { type = string }

variable "db_password" {
  type      = string
  sensitive = true
}

variable "multi_az" {
  type    = bool
  default = true
}

variable "read_replica_count" {
  type    = number
  default = 1
}

variable "backup_retention_days" {
  type    = number
  default = 7
}

variable "deletion_protection" {
  type    = bool
  default = true
}

variable "skip_final_snapshot" {
  type    = bool
  default = false
}

variable "performance_insights_enabled" {
  type    = bool
  default = true
}

variable "enhanced_monitoring_interval" {
  description = "Segundos entre métricas de enhanced monitoring. 0 lo desactiva."
  type        = number
  default     = 60
}

variable "tags" {
  type    = map(string)
  default = {}
}
