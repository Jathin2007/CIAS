#!/usr/bin/env bash
# Create the approved Lambda + CloudWatch + Budgets resources (idempotent; Free Tier).
#   BUDGET_EMAIL=you@example.com ./infrastructure/aws/create-monitoring.sh
set -euo pipefail
cd "$(dirname "$0")"
set -a; source ../../.env; set +a
P=(--profile "${AWS_PROFILE:-rendergrid}" --region "${AWS_REGION:-ap-southeast-2}")
ACCOUNT_ID=$(aws sts get-caller-identity "${P[@]}" --query Account --output text)
REGION="${AWS_REGION:-ap-southeast-2}"
BUCKET="${RG_S3_BUCKET:?}"
FN=rendergrid-object-verifier
ROLE=rendergrid-object-verifier-role
./render.sh >/dev/null
say() { printf '  %s\n' "$*"; }

echo "1. Lambda execution role"
if ! aws iam get-role "${P[@]}" --role-name "$ROLE" >/dev/null 2>&1; then
  aws iam create-role "${P[@]}" --role-name "$ROLE" --path /rendergrid/ --max-session-duration 3600 \
    --assume-role-policy-document file://rendered/lambda-trust-policy.json >/dev/null
  say "created $ROLE"; sleep 10   # IAM propagation before Lambda can assume it
fi
aws iam put-role-policy "${P[@]}" --role-name "$ROLE" --policy-name verifier \
  --policy-document file://rendered/lambda-verifier-policy.json
ROLE_ARN=$(aws iam get-role "${P[@]}" --role-name "$ROLE" --query Role.Arn --output text)

echo "2. Log group (7-day retention)"
aws logs create-log-group "${P[@]}" --log-group-name "/aws/lambda/$FN" 2>/dev/null && say created || say exists
aws logs put-retention-policy "${P[@]}" --log-group-name "/aws/lambda/$FN" --retention-in-days 7

echo "3. Lambda function"
TMP=$(mktemp -d); cp lambda/object_verifier.py "$TMP/" && (cd "$TMP" && zip -q fn.zip object_verifier.py)
if aws lambda get-function "${P[@]}" --function-name "$FN" >/dev/null 2>&1; then
  aws lambda update-function-code "${P[@]}" --function-name "$FN" --zip-file "fileb://$TMP/fn.zip" >/dev/null; say "code updated"
else
  for i in 1 2 3 4 5; do
    aws lambda create-function "${P[@]}" --function-name "$FN" --runtime python3.12 --architectures arm64 \
      --handler object_verifier.handler --role "$ROLE_ARN" --memory-size 128 --timeout 60 \
      --environment "Variables={METRIC_NAMESPACE=RenderGrid}" --zip-file "fileb://$TMP/fn.zip" >/dev/null 2>&1 && break
    say "waiting for the role to propagate ($i)"; sleep 8
  done
  say created
fi
rm -rf "$TMP"
aws lambda wait function-active-v2 "${P[@]}" --function-name "$FN"
aws lambda add-permission "${P[@]}" --function-name "$FN" --statement-id s3-invoke --action lambda:InvokeFunction \
  --principal s3.amazonaws.com --source-arn "arn:aws:s3:::$BUCKET" --source-account "$ACCOUNT_ID" >/dev/null 2>&1 \
  && say "S3 may invoke it" || say "invoke permission exists"

echo "4. Bucket notification (objects under app/ → Lambda)"
aws s3api put-bucket-notification-configuration "${P[@]}" --bucket "$BUCKET" \
  --notification-configuration file://rendered/s3-notification.json
say done

echo "5. App role: publish/read RenderGrid metrics, alarms, verifier status, budget"
aws iam put-role-policy "${P[@]}" --role-name rendergrid-app --policy-name monitoring \
  --policy-document file://rendered/app-role-monitoring-policy.json
say done

echo "6. Alarms (no actions: they only change state)"
aws cloudwatch put-metric-alarm "${P[@]}" --alarm-name RenderGrid-DLQ-not-empty \
  --alarm-description "Messages are waiting in the RenderGrid dead-letter queue" --namespace AWS/SQS \
  --metric-name ApproximateNumberOfMessagesVisible --dimensions Name=QueueName,Value=rendergrid-tasks-dlq \
  --statistic Maximum --period 300 --evaluation-periods 1 --threshold 0 --comparison-operator GreaterThanThreshold \
  --treat-missing-data notBreaching
aws cloudwatch put-metric-alarm "${P[@]}" --alarm-name RenderGrid-verifier-errors \
  --alarm-description "The object verifier Lambda failed" --namespace AWS/Lambda --metric-name Errors \
  --dimensions Name=FunctionName,Value="$FN" --statistic Sum --period 300 --evaluation-periods 1 --threshold 0 \
  --comparison-operator GreaterThanThreshold --treat-missing-data notBreaching
aws cloudwatch put-metric-alarm "${P[@]}" --alarm-name RenderGrid-object-mismatch \
  --alarm-description "An S3 object did not match the SHA-256 RenderGrid recorded" --namespace RenderGrid \
  --metric-name ObjectsMismatched --statistic Sum --period 300 --evaluation-periods 1 --threshold 0 \
  --comparison-operator GreaterThanThreshold --treat-missing-data notBreaching
say "3 alarms"

echo "7. Budget"
if [[ -n "${BUDGET_EMAIL:-}" ]]; then
  if aws budgets describe-budget "${P[@]}" --account-id "$ACCOUNT_ID" --budget-name rendergrid-monthly >/dev/null 2>&1; then
    say "rendergrid-monthly exists"
  else
    aws budgets create-budget "${P[@]}" --account-id "$ACCOUNT_ID" --budget file://rendered/budget.json \
      --notifications-with-subscribers file://rendered/budget-notifications.json
    say "created rendergrid-monthly (USD 1.00; e-mail alerts at 50% actual, 100% forecast)"
  fi
else
  say "skipped (no BUDGET_EMAIL)"
fi
echo "Done."
