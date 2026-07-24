output "application_name" { value = aws_codedeploy_app.main.name }
output "deployment_group_name" { value = aws_codedeploy_deployment_group.main.deployment_group_name }
output "codedeploy_role_arn" { value = aws_iam_role.codedeploy.arn }

output "github_deploy_role_arn" {
  description = "Cargar como secret AWS_DEPLOY_ROLE_ARN en GitHub Actions"
  value       = try(aws_iam_role.github_deploy[0].arn, null)
}
