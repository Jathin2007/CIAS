# Adopt the bucket and queue settings that were applied with the AWS CLI in Phases 5A/5B.
# (Found by the first `terraform plan`, Phase 8: without these, Terraform planned to re-create them.)

data "aws_sqs_queue" "dlq" { name = "rendergrid-tasks-dlq" }
data "aws_sqs_queue" "tasks" { name = "rendergrid-tasks" }

import {
  to = aws_s3_bucket_public_access_block.media
  id = var.bucket_name
}
import {
  to = aws_s3_bucket_ownership_controls.media
  id = var.bucket_name
}
import {
  to = aws_s3_bucket_server_side_encryption_configuration.media
  id = var.bucket_name
}
import {
  to = aws_s3_bucket_versioning.media
  id = var.bucket_name
}
import {
  to = aws_s3_bucket_lifecycle_configuration.media
  id = var.bucket_name
}
import {
  to = aws_s3_bucket_policy.tls_only
  id = var.bucket_name
}
import {
  to = aws_sqs_queue_redrive_allow_policy.dlq
  id = data.aws_sqs_queue.dlq.url
}
import {
  to = aws_sqs_queue_policy.tls_only["dlq"]
  id = data.aws_sqs_queue.dlq.url
}
import {
  to = aws_sqs_queue_policy.tls_only["tasks"]
  id = data.aws_sqs_queue.tasks.url
}
