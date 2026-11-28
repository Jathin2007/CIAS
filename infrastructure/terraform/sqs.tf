# Phase 5B: task queue + dead-letter queue (created with the AWS CLI on 2026-11-28; adopted here).
import {
  to = aws_sqs_queue.dlq
  id = "https://sqs.${var.region}.amazonaws.com/${data.aws_caller_identity.me.account_id}/rendergrid-tasks-dlq"
}

import {
  to = aws_sqs_queue.tasks
  id = "https://sqs.${var.region}.amazonaws.com/${data.aws_caller_identity.me.account_id}/rendergrid-tasks"
}

data "aws_caller_identity" "me" {}

resource "aws_sqs_queue" "dlq" {
  name                      = "rendergrid-tasks-dlq"
  message_retention_seconds = 1209600 # 14 days to inspect and redrive
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "tasks" {
  name                       = "rendergrid-tasks"
  visibility_timeout_seconds = 60    # workers extend it every ~20 s while busy
  message_retention_seconds  = 86400 # Postgres holds the backlog; messages are short-lived tickets
  receive_wait_time_seconds  = 20    # long polling: ~3 requests/min per idle worker
  max_message_size           = 4096
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = 3
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "dlq" {
  queue_url = aws_sqs_queue.dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.tasks.arn]
  })
}

resource "aws_sqs_queue_policy" "tls_only" {
  for_each  = { tasks = aws_sqs_queue.tasks, dlq = aws_sqs_queue.dlq }
  queue_url = each.value.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "sqs:*"
      Resource  = each.value.arn
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
}

output "task_queue_url" {
  value = aws_sqs_queue.tasks.id
}

output "dlq_url" {
  value = aws_sqs_queue.dlq.id
}
