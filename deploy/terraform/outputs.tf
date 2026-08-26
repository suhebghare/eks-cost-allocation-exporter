output "role_arn" {
  description = "Annotate the Kubernetes ServiceAccount with this."
  value       = aws_iam_role.exporter.arn
}

output "ecr_repository_url" {
  description = "Push the exporter image here."
  value       = try(aws_ecr_repository.exporter[0].repository_url, null)
}

output "service_account_annotation" {
  description = "Ready-to-paste kubectl command to wire up IRSA."
  value = format(
    "kubectl annotate sa %s -n %s eks.amazonaws.com/role-arn=%s --overwrite",
    var.service_account_name, var.namespace, aws_iam_role.exporter.arn
  )
}
