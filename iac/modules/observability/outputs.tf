output "critical_topic_arn" { value = aws_sns_topic.critical.arn }
output "warning_topic_arn" { value = aws_sns_topic.warning.arn }
output "dashboard_name" { value = aws_cloudwatch_dashboard.main.dashboard_name }

output "dashboard_url" {
  value = "https://${var.region}.console.aws.amazon.com/cloudwatch/home?region=${var.region}#dashboards:name=${aws_cloudwatch_dashboard.main.dashboard_name}"
}
