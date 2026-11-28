#!/usr/bin/env bash
# Render the policy templates with your account ID and bucket into infrastructure/aws/rendered/
# (git-ignored), e.g. to apply them with the AWS CLI. Reads AWS_PROFILE and RG_S3_BUCKET from .env.
set -euo pipefail
cd "$(dirname "$0")"
set -a; source ../../.env; set +a
ACCOUNT_ID=$(aws sts get-caller-identity --profile "${AWS_PROFILE:-rendergrid}" --query Account --output text)
BUCKET="${RG_S3_BUCKET:?set RG_S3_BUCKET in .env}"
mkdir -p rendered
for t in *.json.tmpl; do
  sed -e "s/\${ACCOUNT_ID}/$ACCOUNT_ID/g" -e "s/\${BUCKET}/$BUCKET/g" -e "s/\${REGION}/${AWS_REGION:-ap-southeast-2}/g" -e "s/\${BUDGET_EMAIL}/${BUDGET_EMAIL:-}/g" "$t" > "rendered/${t%.tmpl}"
done
ls rendered
