output "primary_endpoint" { value = aws_db_instance.primary.address }
output "primary_identifier" { value = aws_db_instance.primary.identifier }
output "port" { value = aws_db_instance.primary.port }
output "database_name" { value = aws_db_instance.primary.db_name }

output "replica_endpoints" {
  value = aws_db_instance.replica[*].address
}

output "replica_identifiers" {
  value = aws_db_instance.replica[*].identifier
}
