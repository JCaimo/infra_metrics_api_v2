variable "name_prefix" {
  description = "Prefijo para nombrar los recursos"
  type        = string
}

variable "region" {
  description = "Región de AWS"
  type        = string
}

variable "vpc_cidr" {
  description = "CIDR de la VPC"
  type        = string
  default     = "10.0.0.0/16"
}

variable "az_count" {
  description = "Cantidad de AZs. Mínimo 2 para alta disponibilidad."
  type        = number
  default     = 3

  validation {
    condition     = var.az_count >= 2
    error_message = "Se requieren al menos 2 AZs para alta disponibilidad."
  }
}

variable "flow_log_retention_days" {
  description = "Retención de los VPC flow logs"
  type        = number
  default     = 14
}

variable "tags" {
  description = "Tags comunes"
  type        = map(string)
  default     = {}
}
