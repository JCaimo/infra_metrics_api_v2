variable "name_prefix" { type = string }
variable "vpc_id" { type = string }
variable "public_subnet_ids" { type = list(string) }
variable "security_group_id" { type = string }
variable "certificate_arn" {
  description = <<-DESC
    ARN del certificado de ACM para el listener HTTPS.

    Si es null, el ALB expone HTTP sin cifrar en el puerto 80. Ese modo existe
    únicamente para desplegar una demo sin dominio propio y NO es apto para
    producción: las API keys viajarían en claro.
  DESC
  type        = string
  default     = null
}

variable "app_port" {
  type    = number
  default = 8000
}

variable "health_check_path" {
  type    = string
  default = "/health/ready"
}

variable "deletion_protection" {
  type    = bool
  default = true
}

variable "access_logs_bucket" {
  type    = string
  default = null
}

variable "waf_enabled" {
  type    = bool
  default = true
}

variable "waf_rate_limit" {
  description = "Requests por IP en 5 minutos antes de bloquear"
  type        = number
  default     = 20000
}

variable "tags" {
  type    = map(string)
  default = {}
}
