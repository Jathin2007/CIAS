# Least-privilege role for the application (assumed by the credential broker).
import {
  to = aws_iam_role.app
  id = "rendergrid-app"
}

import {
  to = aws_iam_role_policy.app_s3
  id = "rendergrid-app:rendergrid-app-s3"
}

resource "aws_iam_role" "app" {
  name                 = "rendergrid-app"
  path                 = "/rendergrid/"
  description          = "RenderGrid AI application: S3 app/ prefix only"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OnlyTheOwnersAdminRoleMayAssume"
      Effect    = "Allow"
      Principal = { AWS = var.admin_role_arn }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "app_s3" {
  name = "rendergrid-app-s3"
  role = aws_iam_role.app.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ListOnlyTheAppPrefix"
        Effect    = "Allow"
        Action    = ["s3:ListBucket", "s3:ListBucketVersions"]
        Resource  = aws_s3_bucket.media.arn
        Condition = { StringLike = { "s3:prefix" = [var.app_prefix, "${var.app_prefix}*"] } }
      },
      {
        Sid    = "ObjectsUnderAppPrefix"
        Effect = "Allow"
        Action = [
          "s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectAttributes", "s3:GetObjectVersionAttributes",
          "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts",
        ]
        Resource = "${aws_s3_bucket.media.arn}/${var.app_prefix}*"
      },
      {
        Sid    = "ReadBucketSettingsForDiagnostics"
        Effect = "Allow"
        Action = [
          "s3:GetBucketLocation", "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration",
          "s3:GetLifecycleConfiguration", "s3:GetBucketPublicAccessBlock", "s3:GetBucketOwnershipControls",
          "s3:GetBucketPolicyStatus",
        ]
        Resource = aws_s3_bucket.media.arn
      },
    ]
  })
}

output "app_role_arn" {
  value = aws_iam_role.app.arn
}

# ---- Phase 5B ----------------------------------------------------------------------------

import {
  to = aws_iam_role_policy.app_sqs
  id = "rendergrid-app:rendergrid-app-sqs"
}

resource "aws_iam_role_policy" "app_sqs" {
  name = "rendergrid-app-sqs"
  role = aws_iam_role.app.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "DispatchTasks"
        Effect   = "Allow"
        Action   = ["sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"]
        Resource = aws_sqs_queue.tasks.arn
      },
      {
        Sid    = "InspectAndRedriveDeadLetters"
        Effect = "Allow"
        Action = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:SendMessage",
                  "sqs:GetQueueAttributes", "sqs:GetQueueUrl"]
        Resource = aws_sqs_queue.dlq.arn
      },
    ]
  })
}

import {
  to = aws_iam_role.worker
  id = "rendergrid-worker"
}

import {
  to = aws_iam_role_policy.worker_sqs
  id = "rendergrid-worker:rendergrid-worker-sqs"
}

resource "aws_iam_role" "worker" {
  name                 = "rendergrid-worker"
  path                 = "/rendergrid/"
  description          = "RenderGrid AI workers: consume the SQS task queue only"
  max_session_duration = 3600
  assume_role_policy   = aws_iam_role.app.assume_role_policy
}

resource "aws_iam_role_policy" "worker_sqs" {
  name = "rendergrid-worker-sqs"
  role = aws_iam_role.worker.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "ConsumeTheTaskQueueOnly"
      Effect   = "Allow"
      Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"]
      Resource = aws_sqs_queue.tasks.arn
    }]
  })
}

output "worker_role_arn" {
  value = aws_iam_role.worker.arn
}

# AWS Budgets: intentionally not managed yet (the owner skipped it; it needs an alert e-mail).
