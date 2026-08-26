variable "region" {
  description = "AWS region hosting the EKS cluster."
  type        = string
  default     = "ap-south-1"
}

variable "cluster_name" {
  description = "Name of an EXISTING EKS cluster. This module does not create one."
  type        = string
}

variable "namespace" {
  description = "Kubernetes namespace the exporter runs in."
  type        = string
  default     = "observability"
}

variable "service_account_name" {
  description = "Kubernetes service account name the IAM role is bound to."
  type        = string
  default     = "cost-exporter"
}

variable "create_ecr_repository" {
  description = "Create an ECR repo for the image. Set false if you push elsewhere."
  type        = bool
  default     = true
}

variable "tags" {
  description = "Tags applied to every created resource."
  type        = map(string)
  default = {
    Project   = "eks-cost-allocation-exporter"
    ManagedBy = "terraform"
  }
}
