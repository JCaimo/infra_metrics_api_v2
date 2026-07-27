variable "name_prefix" { type = string }

variable "origin_domain_name" {
  description = "DNS name del ALB al que CloudFront le manda el trafico en cache miss"
  type        = string
}

variable "origin_protocol_policy" {
  description = <<-DESC
    Como habla CloudFront con el ALB puertas adentro.
    "https-only" si el ALB tiene certificado (produccion).
    "http-only" si el ALB no tiene TLS propio (demo sin dominio) — el
    tramo publico sigue siendo HTTPS gracias al certificado de CloudFront,
    solo el tramo interno CloudFront-a-ALB queda sin cifrar.
  DESC
  type    = string
  default = "https-only"

  validation {
    condition     = contains(["https-only", "http-only", "match-viewer"], var.origin_protocol_policy)
    error_message = "Debe ser https-only, http-only o match-viewer."
  }
}

variable "acm_certificate_arn" {
  description = <<-DESC
    Certificado ACM en us-east-1 para un dominio propio. Si es null, se usa
    el certificado por defecto de CloudFront (*.cloudfront.net) — funciona
    igual de bien para la demo, solo que con el dominio que asigna AWS en
    vez de uno propio.
  DESC
  type    = string
  default = null
}

variable "edge_cache_ttl_seconds" {
  description = <<-DESC
    TTL fijo para las rutas cacheables en el borde. 60 segundos, apenas por
    encima del TTL de 30s que la propia app usa para la ventana en curso en
    Redis — asi el edge nunca sirve algo mas viejo de lo que la app misma
    consideraria aceptable.
  DESC
  type    = number
  default = 60
}

variable "price_class" {
  description = "PriceClass_100 = solo Norteamerica y Europa (el mas barato). PriceClass_All = todas las regiones edge."
  type        = string
  default     = "PriceClass_100"
}

variable "tags" {
  type    = map(string)
  default = {}
}
