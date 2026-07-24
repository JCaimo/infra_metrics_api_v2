output "alb_arn" { value = aws_lb.main.arn }
output "alb_dns_name" { value = aws_lb.main.dns_name }
output "alb_zone_id" { value = aws_lb.main.zone_id }
output "alb_arn_suffix" { value = aws_lb.main.arn_suffix }

output "blue_target_group_arn" { value = aws_lb_target_group.app["blue"].arn }
output "green_target_group_arn" { value = aws_lb_target_group.app["green"].arn }
output "blue_target_group_name" { value = aws_lb_target_group.app["blue"].name }
output "green_target_group_name" { value = aws_lb_target_group.app["green"].name }
output "blue_target_group_arn_suffix" { value = aws_lb_target_group.app["blue"].arn_suffix }

# CodeDeploy necesita los ARN de los listeners de produccion y de test,
# sin importar si son HTTP o HTTPS.
output "prod_listener_arn" {
  description = "Listener que recibe trafico de produccion (443 con TLS, 80 sin TLS)"
  value = local.tls_enabled ? aws_lb_listener.https[0].arn : aws_lb_listener.http_plain[0].arn
}

output "test_listener_arn" {
  description = "Listener para validar la version green (8443 con TLS, 8080 sin TLS)"
  value = local.tls_enabled ? aws_lb_listener.test_https[0].arn : aws_lb_listener.test_http[0].arn
}

output "tls_enabled" {
  description = "Si el ALB termina TLS. false significa trafico en claro."
  value       = local.tls_enabled
}

output "api_url" {
  description = "URL base de la API"
  value       = local.tls_enabled ? "https://${aws_lb.main.dns_name}" : "http://${aws_lb.main.dns_name}"
}
