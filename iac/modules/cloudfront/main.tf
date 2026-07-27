# CloudFront delante del ALB.
#
# Por qué existe: el WAF cobra por request inspeccionada, y a 10k RPS eso
# resulta en ~$15.768/mes — 23 veces más que todo el cómputo junto (ver
# docs/COST.md). CloudFront cachea en el edge las rutas de lectura que más
# se repiten, así que una fracción del tráfico nunca llega a tocar el ALB
# ni al WAF que tiene delante.
#
# Decisión clave: el WAF NO se mueve a CloudFront. Un WAF con scope
# CLOUDFRONT tiene que crearse en us-east-1 sin importar en qué región esté
# el resto de la infraestructura, lo que exige un segundo provider aliased
# y duplica el WAF (uno regional para el ALB, otro global para CloudFront).
# En cambio, dejamos el WAF regional exactamente donde estaba, en el ALB, y
# CloudFront simplemente reduce cuánto tráfico llega hasta ahí. Mismo
# ahorro, la mitad de la complejidad.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

# --- Políticas de cache ---
#
# Las rutas de lectura más repetidas (disponibilidad y timeline) se cachean
# con un TTL corto y fijo de 60 segundos. No leemos Cache-Control del origen
# porque la aplicación no lo emite hoy — es la primera mejora que agregaría
# después de esto: que el endpoint de disponibilidad mande Cache-Control con
# el mismo criterio que ya usa para Redis (24h si es precomputado, 30s si es
# parcial), y que esta política pase a respetar ese header en vez de un TTL
# fijo.
#
# La API key se incluye en la clave de cache a propósito: sin esto, una
# request con una key inválida podría recibir la respuesta cacheada de una
# request anterior con una key válida, saltándose la autenticación por
# completo en los aciertos de cache. Con la key en la clave, un cliente sin
# key o con una key distinta simplemente no encuentra nada en cache, y la
# request sigue de largo hasta el origen, donde se autentica de verdad.
resource "aws_cloudfront_cache_policy" "read_endpoints" {
  name        = "${var.name_prefix}-read-endpoints"
  comment     = "Cache corto para disponibilidad y timeline, particionado por API key"
  default_ttl = var.edge_cache_ttl_seconds
  max_ttl     = var.edge_cache_ttl_seconds
  min_ttl     = 0

  parameters_in_cache_key_and_forwarded_to_origin {
    cookies_config { cookie_behavior = "none" }
    query_strings_config { query_string_behavior = "all" }

    headers_config {
      header_behavior = "whitelist"
      headers { items = ["X-API-Key"] }
    }
  }
}

# Todo lo que no está en la lista de rutas cacheables usa esta: sin cache.
# Cubre escrituras, health checks, métricas, la página de demo, y el día en
# curso — nada de esto debería servirse desde el edge.
data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

# Reenvía todo al origen tal cual — headers, cookies, query strings. El
# origen es un único ALB que ya controlamos, así que no hay razón para
# recortar lo que CloudFront le manda.
data "aws_cloudfront_origin_request_policy" "all_viewer" {
  name = "Managed-AllViewer"
}

# --- Distribución ---

resource "aws_cloudfront_distribution" "main" {
  enabled     = true
  comment     = "${var.name_prefix} - cache de borde delante del ALB"
  price_class = var.price_class
  http_version = "http2and3"

  origin {
    domain_name = var.origin_domain_name
    origin_id   = "alb"

    custom_origin_config {
      http_port              = 80
      https_port              = 443
      origin_protocol_policy  = var.origin_protocol_policy
      origin_ssl_protocols    = ["TLSv1.2"]
      origin_read_timeout     = 30
      origin_keepalive_timeout = 5
    }
  }

  # Default: sin cache. Cualquier ruta no listada abajo pasa directo al
  # origen — es la opción segura por defecto para no cachear algo que no
  # debería por descuido.
  default_cache_behavior {
    target_origin_id       = "alb"
    viewer_protocol_policy  = "redirect-to-https"
    allowed_methods         = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_viewer.id
    compress                 = true
  }

  # Disponibilidad: la ruta más consultada, y la que más se beneficia del
  # cache porque los rangos históricos no cambian nunca.
  ordered_cache_behavior {
    path_pattern             = "/api/v1/services/*/availability"
    target_origin_id         = "alb"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = aws_cloudfront_cache_policy.read_endpoints.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_viewer.id
    compress                 = true
  }

  # Timeline: mismo criterio que availability.
  ordered_cache_behavior {
    path_pattern             = "/api/v1/services/*/timeline"
    target_origin_id         = "alb"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = aws_cloudfront_cache_policy.read_endpoints.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_viewer.id
    compress                 = true
  }

  restrictions {
    geo_restriction { restriction_type = "none" }
  }

  # Sin dominio propio, usamos el certificado por defecto de CloudFront.
  # Esto le da HTTPS al cliente final aunque el ALB de origen hable HTTP
  # puro puertas adentro — el certificado de CloudFront cubre el tramo
  # público, que es el que importa para el cliente.
  viewer_certificate {
    cloudfront_default_certificate = var.acm_certificate_arn == null
    acm_certificate_arn            = var.acm_certificate_arn
    ssl_support_method              = var.acm_certificate_arn == null ? null : "sni-only"
    minimum_protocol_version        = "TLSv1.2_2021"
  }

  tags = var.tags
}
