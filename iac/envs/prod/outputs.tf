output "api_url" {
  description = "URL publica de la API - via CloudFront, no directo al ALB"
  value       = module.cloudfront.api_url
}

output "alb_direct_url" {
  description = "URL directa del ALB. Solo para debug: el security group ya no la deja pasar desde afuera de CloudFront."
  value       = module.alb.api_url
}

output "cloudfront_distribution_id" {
  description = "Para invalidar cache manualmente: aws cloudfront create-invalidation --distribution-id <esto> --paths '/*'"
  value       = module.cloudfront.distribution_id
}

output "tls_enabled" {
  description = "false significa que el trafico viaja sin cifrar (solo demo)"
  value       = module.alb.tls_enabled
}

output "alb_dns_name" { value = module.alb.alb_dns_name }
output "alb_zone_id" { value = module.alb.alb_zone_id }

output "ecr_repository_url" {
  description = "Destino del push de imágenes desde el pipeline"
  value       = module.ecs.ecr_repository_url
}

output "ecs_cluster_name" { value = module.ecs.cluster_name }
output "ecs_service_name" { value = module.ecs.service_name }
output "task_definition_family" { value = module.ecs.task_definition_family }

output "database_endpoint" {
  value     = module.rds.primary_endpoint
  sensitive = true
}

output "database_replica_endpoints" {
  value     = module.rds.replica_endpoints
  sensitive = true
}

output "cache_endpoint" {
  value     = module.ecs.cache_endpoint
  sensitive = true
}

output "db_secret_arn" { value = module.security.db_secret_arn }
output "api_keys_secret_arn" { value = module.security.api_keys_secret_arn }

output "dashboard_url" { value = module.observability.dashboard_url }
output "critical_alerts_topic" { value = module.observability.critical_topic_arn }

output "blue_target_group_name" { value = module.alb.blue_target_group_name }
output "green_target_group_name" { value = module.alb.green_target_group_name }
output "prod_listener_arn" { value = module.alb.prod_listener_arn }
output "test_listener_arn" { value = module.alb.test_listener_arn }

output "log_group_name" { value = module.ecs.log_group_name }

output "codedeploy_application" { value = module.codedeploy.application_name }
output "codedeploy_deployment_group" { value = module.codedeploy.deployment_group_name }

output "github_deploy_role_arn" {
  description = "Cargar como secret AWS_DEPLOY_ROLE_ARN en GitHub"
  value       = module.codedeploy.github_deploy_role_arn
}
