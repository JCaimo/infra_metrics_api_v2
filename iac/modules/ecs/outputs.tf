output "cluster_name" { value = aws_ecs_cluster.main.name }
output "cluster_arn" { value = aws_ecs_cluster.main.arn }
output "service_name" { value = aws_ecs_service.app.name }
output "task_definition_arn" { value = aws_ecs_task_definition.app.arn }
output "task_definition_family" { value = aws_ecs_task_definition.app.family }

output "ecr_repository_url" { value = aws_ecr_repository.app.repository_url }
output "ecr_repository_name" { value = aws_ecr_repository.app.name }

output "cache_endpoint" {
  value = aws_elasticache_replication_group.main.primary_endpoint_address
}

output "log_group_name" { value = aws_cloudwatch_log_group.app.name }
output "job_log_group_name" { value = aws_cloudwatch_log_group.job.name }
output "precompute_task_definition_arn" { value = aws_ecs_task_definition.precompute.arn }
