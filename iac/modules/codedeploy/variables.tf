variable "name_prefix" { type = string }
variable "region" { type = string }

variable "cluster_name" { type = string }
variable "service_name" { type = string }

variable "prod_listener_arn" { type = string }
variable "test_listener_arn" { type = string }
variable "blue_target_group_name" { type = string }
variable "green_target_group_name" { type = string }

variable "deployment_config" {
  description = <<-DESC
    Estrategia de desvío de tráfico:
      ECSAllAtOnce                    -> todo de golpe (el más rápido, el más riesgoso)
      ECSLinear10PercentEvery1Minutes -> canary progresivo
      ECSCanary10Percent5Minutes      -> 10% por 5 min, después el resto
  DESC
  type    = string
  default = "CodeDeployDefault.ECSCanary10Percent5Minutes"
}

variable "termination_wait_minutes" {
  description = <<-DESC
    Minutos que la versión anterior sigue viva tras el switch.
    Es la ventana de rollback barato. Se paga capacidad doble durante ese tiempo.
  DESC
  type    = number
  default = 15
}

variable "wait_for_approval" {
  description = "Requiere aprobación manual antes de desviar el tráfico a green"
  type        = bool
  default     = false
}

variable "approval_timeout_minutes" {
  type    = number
  default = 60
}

variable "alarm_names" {
  description = "Alarmas de CloudWatch que abortan y revierten el deploy"
  type        = list(string)
  default     = []
}

variable "create_github_oidc_role" {
  type    = bool
  default = true
}

variable "github_repository" {
  description = "org/repo habilitado para asumir el rol vía OIDC"
  type        = string
  default     = "mi-org/infra-metrics-api"
}

variable "github_allowed_refs" {
  description = "Refs de git desde las que se puede desplegar"
  type        = list(string)
  default     = ["ref:refs/heads/main", "environment:production", "environment:staging"]
}

variable "passable_role_arns" {
  type    = list(string)
  default = []
}

variable "readable_secret_arns" {
  type    = list(string)
  default = []
}

variable "tags" {
  type    = map(string)
  default = {}
}
