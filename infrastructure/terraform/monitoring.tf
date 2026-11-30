# Phase 8: object-verifier Lambda, CloudWatch alarms, app monitoring permissions and the budget.
# Created first with infrastructure/aws/create-monitoring.sh (approved by the owner); the import
# blocks adopt those live resources, so `terraform plan` must show imports and no changes.

variable "budget_email" {
  type        = string
  description = "Address for AWS Budgets alerts (set in terraform.tfvars, git-ignored)"
}

locals {
  fn_name = "rendergrid-object-verifier"
  fn_log  = "/aws/lambda/rendergrid-object-verifier"
}

data "archive_file" "verifier" {
  type        = "zip"
  source_file = "${path.module}/../aws/lambda/object_verifier.py"
  output_path = "${path.module}/.build/object_verifier.zip"
}

import {
  to = aws_iam_role.verifier
  id = "rendergrid-object-verifier-role"
}
resource "aws_iam_role" "verifier" {
  name                 = "rendergrid-object-verifier-role"
  path                 = "/rendergrid/"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole",
    Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.me.account_id } } }]
  })
}

import {
  to = aws_iam_role_policy.verifier
  id = "rendergrid-object-verifier-role:verifier"
}
resource "aws_iam_role_policy" "verifier" {
  name = "verifier"
  role = aws_iam_role.verifier.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "OwnLogsOnly", Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"],
      Resource = "arn:aws:logs:${var.region}:${data.aws_caller_identity.me.account_id}:log-group:${local.fn_log}:*" },
      { Sid = "ReadAppObjectsOnly", Effect = "Allow", Action = ["s3:GetObject", "s3:GetObjectVersion"],
      Resource = "arn:aws:s3:::${var.bucket_name}/app/*" },
      { Sid = "RenderGridMetricsOnly", Effect = "Allow", Action = "cloudwatch:PutMetricData", Resource = "*",
      Condition = { StringEquals = { "cloudwatch:namespace" = "RenderGrid" } } },
    ]
  })
}

import {
  to = aws_cloudwatch_log_group.verifier
  id = "/aws/lambda/rendergrid-object-verifier"
}
resource "aws_cloudwatch_log_group" "verifier" {
  name              = local.fn_log
  retention_in_days = 7
}

import {
  to = aws_lambda_function.verifier
  id = "rendergrid-object-verifier"
}
resource "aws_lambda_function" "verifier" {
  function_name    = local.fn_name
  role             = aws_iam_role.verifier.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "object_verifier.handler"
  memory_size      = 128
  timeout          = 60
  filename         = data.archive_file.verifier.output_path
  source_code_hash = data.archive_file.verifier.output_base64sha256
  environment { variables = { METRIC_NAMESPACE = "RenderGrid" } }
}

import {
  to = aws_lambda_permission.s3
  id = "rendergrid-object-verifier/s3-invoke"
}
resource "aws_lambda_permission" "s3" {
  statement_id   = "s3-invoke"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.verifier.function_name
  principal      = "s3.amazonaws.com"
  source_arn     = "arn:aws:s3:::${var.bucket_name}"
  source_account = data.aws_caller_identity.me.account_id
}

import {
  to = aws_s3_bucket_notification.verifier
  id = var.bucket_name
}
resource "aws_s3_bucket_notification" "verifier" {
  bucket = var.bucket_name
  lambda_function {
    id                  = "rendergrid-object-verifier"
    lambda_function_arn = aws_lambda_function.verifier.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "app/"
  }
}

import {
  to = aws_iam_role_policy.app_monitoring
  id = "rendergrid-app:monitoring"
}
resource "aws_iam_role_policy" "app_monitoring" {
  name = "monitoring"
  role = aws_iam_role.app.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "PublishRenderGridMetrics", Effect = "Allow", Action = "cloudwatch:PutMetricData", Resource = "*",
      Condition = { StringEquals = { "cloudwatch:namespace" = "RenderGrid" } } },
      { Sid = "ReadMetricsAndAlarms", Effect = "Allow", Action = ["cloudwatch:GetMetricStatistics", "cloudwatch:DescribeAlarms"], Resource = "*" },
      { Sid = "ReadVerifierStatus", Effect = "Allow", Action = ["lambda:GetFunctionConfiguration"], Resource = aws_lambda_function.verifier.arn },
      { Sid = "ReadVerifierLog", Effect = "Allow", Action = ["logs:FilterLogEvents"],
      Resource = "arn:aws:logs:${var.region}:${data.aws_caller_identity.me.account_id}:log-group:${local.fn_log}:*" },
      { Sid = "ReadOwnBudget", Effect = "Allow", Action = ["budgets:ViewBudget"],
      Resource = "arn:aws:budgets::${data.aws_caller_identity.me.account_id}:budget/rendergrid-monthly" },
    ]
  })
}

import {
  to = aws_cloudwatch_metric_alarm.dlq
  id = "RenderGrid-DLQ-not-empty"
}
resource "aws_cloudwatch_metric_alarm" "dlq" {
  alarm_name          = "RenderGrid-DLQ-not-empty"
  alarm_description   = "Messages are waiting in the RenderGrid dead-letter queue"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = "rendergrid-tasks-dlq" }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

import {
  to = aws_cloudwatch_metric_alarm.verifier_errors
  id = "RenderGrid-verifier-errors"
}
resource "aws_cloudwatch_metric_alarm" "verifier_errors" {
  alarm_name          = "RenderGrid-verifier-errors"
  alarm_description   = "The object verifier Lambda failed"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = local.fn_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

import {
  to = aws_cloudwatch_metric_alarm.mismatch
  id = "RenderGrid-object-mismatch"
}
resource "aws_cloudwatch_metric_alarm" "mismatch" {
  alarm_name          = "RenderGrid-object-mismatch"
  alarm_description   = "An S3 object did not match the SHA-256 RenderGrid recorded"
  namespace           = "RenderGrid"
  metric_name         = "ObjectsMismatched"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

import {
  to = aws_budgets_budget.monthly
  id = "${data.aws_caller_identity.me.account_id}:rendergrid-monthly"
}
resource "aws_budgets_budget" "monthly" {
  name         = "rendergrid-monthly"
  budget_type  = "COST"
  limit_amount = "1.0"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"
  notification {
    notification_type          = "ACTUAL"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 50
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.budget_email]
  }
  notification {
    notification_type          = "FORECASTED"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.budget_email]
  }
}
