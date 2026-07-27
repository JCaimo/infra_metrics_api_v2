output "domain_name" {
  description = "Dominio publico de CloudFront (*.cloudfront.net o el propio si hay ACM)"
  value       = aws_cloudfront_distribution.main.domain_name
}

output "distribution_id" {
  value = aws_cloudfront_distribution.main.id
}

output "distribution_arn" {
  value = aws_cloudfront_distribution.main.arn
}

output "api_url" {
  description = "URL publica de la API, ahora sirviendo a traves de CloudFront"
  value       = "https://${aws_cloudfront_distribution.main.domain_name}"
}
