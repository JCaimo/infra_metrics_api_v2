output "alb_security_group_id" { value = aws_security_group.alb.id }
output "ecs_security_group_id" { value = aws_security_group.ecs_tasks.id }
output "database_security_group_id" { value = aws_security_group.database.id }
output "cache_security_group_id" { value = aws_security_group.cache.id }

output "kms_key_arn" { value = aws_kms_key.main.arn }
output "kms_key_id" { value = aws_kms_key.main.key_id }

output "db_secret_arn" { value = aws_secretsmanager_secret.db_credentials.arn }
output "api_keys_secret_arn" { value = aws_secretsmanager_secret.api_keys.arn }

output "db_password" {
  value     = random_password.db.result
  sensitive = true
}

output "execution_role_arn" { value = aws_iam_role.execution.arn }
output "task_role_arn" { value = aws_iam_role.task.arn }
output "execution_role_name" { value = aws_iam_role.execution.name }
