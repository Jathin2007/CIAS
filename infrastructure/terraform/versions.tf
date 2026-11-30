# RenderGrid AI — AWS resources for hybrid cloud mode.
# Mirrors exactly what was applied with the AWS CLI on 2026-11-28 (see docs/phase-5a-report.md).
# NOT validated: Terraform is not installed on the development Mac. Run `terraform plan` first;
# `terraform apply` must only be run after explicit approval. Creates NO billable compute.
terraform {
  required_version = ">= 1.6"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.0" }
    archive = { source = "hashicorp/archive", version = "~> 2.7" }
  }
}

provider "aws" {
  region  = var.region
  profile = var.profile
  default_tags { tags = { project = "rendergrid" } }
}
