variable "name_prefix" { type = string }
variable "region" { type = string }
variable "vpc_id" { type = string }
variable "vpc_cidr" { type = string }

variable "app_port" {
  type    = number
  default = 8000
}

variable "db_username" {
  type    = string
  default = "infra_admin"
}

variable "secret_recovery_days" {
  description = "Ventana de recuperación de secretos. 0 permite borrado inmediato (útil en dev)."
  type        = number
  default     = 7
}

variable "tags" {
  type    = map(string)
  default = {}
}
