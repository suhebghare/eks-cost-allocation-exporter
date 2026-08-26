# ---------------------------------------------------------------------------
# Looks up an EXISTING cluster. Creating an EKS cluster here would make trying
# this out slow and expensive, so bring your own.
# ---------------------------------------------------------------------------

data "aws_caller_identity" "current" {}

data "aws_eks_cluster" "this" {
  name = var.cluster_name
}

# The cluster's OIDC issuer, minus the scheme - IRSA trust policies key off this.
locals {
  oidc_issuer = replace(data.aws_eks_cluster.this.identity[0].oidc[0].issuer, "https://", "")
}

data "aws_iam_openid_connect_provider" "this" {
  url = data.aws_eks_cluster.this.identity[0].oidc[0].issuer
}

# ---------------------------------------------------------------------------
# IAM: strictly read-only. The exporter never mutates anything, so there is no
# reason for this role to be able to.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "read_only" {
  statement {
    sid    = "PriceList"
    effect = "Allow"
    actions = [
      "pricing:GetProducts",
      "pricing:DescribeServices",
      "pricing:GetAttributeValues",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "InventoryRead"
    effect = "Allow"
    actions = [
      "rds:DescribeDBInstances",
      "elasticache:DescribeCacheClusters",
      "dynamodb:DescribeTable",
      "dynamodb:ListTables",
    ]
    resources = ["*"]
  }

  statement {
    sid       = "ConsumedCapacityMetrics"
    effect    = "Allow"
    actions   = ["cloudwatch:GetMetricStatistics"]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "read_only" {
  name        = "${var.cluster_name}-cost-exporter-readonly"
  description = "Read-only inventory + pricing access for the EKS cost allocation exporter"
  policy      = data.aws_iam_policy_document.read_only.json
  tags        = var.tags
}

data "aws_iam_policy_document" "assume_role" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.this.arn]
    }

    # Scope the trust to exactly one service account. Without the :sub condition
    # any pod in the cluster could assume this role.
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_issuer}:sub"
      values   = ["system:serviceaccount:${var.namespace}:${var.service_account_name}"]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_issuer}:aud"
      values   = ["sts.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "exporter" {
  name               = "${var.cluster_name}-cost-exporter"
  description        = "IRSA role for the EKS cost allocation exporter"
  assume_role_policy = data.aws_iam_policy_document.assume_role.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "exporter" {
  role       = aws_iam_role.exporter.name
  policy_arn = aws_iam_policy.read_only.arn
}

# ---------------------------------------------------------------------------
# ECR (optional)
# ---------------------------------------------------------------------------

resource "aws_ecr_repository" "exporter" {
  count = var.create_ecr_repository ? 1 : 0

  name                 = "cost-exporter"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  tags = var.tags
}

resource "aws_ecr_lifecycle_policy" "exporter" {
  count      = var.create_ecr_repository ? 1 : 0
  repository = aws_ecr_repository.exporter[0].name

  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the 10 most recent images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 10
      }
      action = { type = "expire" }
    }]
  })
}
