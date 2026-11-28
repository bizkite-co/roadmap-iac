#!/usr/bin/env bash
set -euo pipefail

readonly expected_source_account="865664998993"
readonly expected_target_account="678086717998"
readonly source_secret_id="roadmap/uat/mfa-encryption-key"
readonly target_secret_id="roadmap/uat/mfa-encryption-key"
readonly region="${AWS_REGION:-us-west-1}"
readonly source_profile="${SOURCE_AWS_PROFILE:-westmonroe-support}"

# The source profile retrieves the original UAT key from the management account.
source_account="$(aws sts get-caller-identity --profile "$source_profile" --query Account --output text)"
if [[ "$source_account" != "$expected_source_account" ]]; then
  echo "Refusing to read the UAT key from AWS account $source_account." >&2
  exit 1
fi

# The caller must source uat.env so writes are made in the dedicated UAT account.
unset AWS_PROFILE
target_account="$(aws sts get-caller-identity --query Account --output text)"
if [[ "$target_account" != "$expected_target_account" ]]; then
  echo "Refusing to import the UAT key into AWS account $target_account." >&2
  exit 1
fi

umask 077
work_dir="$(mktemp -d)"
cleanup() { rm -rf "$work_dir"; }
trap cleanup EXIT
source_file="$work_dir/source-key"
target_file="$work_dir/target-key"

aws secretsmanager get-secret-value \
  --profile "$source_profile" --secret-id "$source_secret_id" --region "$region" \
  --query SecretString --output text > "$source_file"
python3 - "$source_file" <<'PY'
import base64
import pathlib
import sys

value = pathlib.Path(sys.argv[1]).read_text().strip()
if len(base64.b64decode(value, validate=True)) != 32:
    raise SystemExit("The original UAT MFA key is not a 32-byte AES key.")
PY

if aws secretsmanager describe-secret --secret-id "$target_secret_id" --region "$region" >/dev/null 2>&1; then
  aws secretsmanager get-secret-value \
    --secret-id "$target_secret_id" --region "$region" \
    --query SecretString --output text > "$target_file"
  if cmp -s "$source_file" "$target_file"; then
    echo "The original UAT MFA key is already present in the UAT sub-account."
    exit 0
  fi
  aws secretsmanager put-secret-value \
    --secret-id "$target_secret_id" --secret-string "file://$source_file" --region "$region" \
    --query ARN --output text >/dev/null
  echo "Updated the UAT sub-account secret with the original UAT MFA key."
else
  aws secretsmanager create-secret \
    --name "$target_secret_id" \
    --description "UAT MFA encryption key for the restored Roadmap UAT database" \
    --secret-string "file://$source_file" \
    --tags Key=Environment,Value=UAT Key=ManagedBy,Value=roadmap-iac \
    --region "$region" --query ARN --output text >/dev/null
  echo "Copied the original UAT MFA key into the UAT sub-account."
fi
