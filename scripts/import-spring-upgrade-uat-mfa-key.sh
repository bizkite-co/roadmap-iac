#!/usr/bin/env bash
set -euo pipefail

readonly expected_source_account="865664998993"
readonly expected_target_account="678086717998"
readonly source_secret_id="roadmap/uat/mfa-encryption-key"
readonly target_secret_id="roadmap/uat/mfa-encryption-key"
readonly region="${AWS_REGION:-us-west-1}"
readonly source_profile="${SOURCE_AWS_PROFILE:-westmonroe-support}"

target_access_key_id="${AWS_ACCESS_KEY_ID:-}"
target_secret_access_key="${AWS_SECRET_ACCESS_KEY:-}"
target_session_token="${AWS_SESSION_TOKEN:-}"
unset AWS_PROFILE

source_aws() {
  if [[ -n "${SOURCE_AWS_ACCESS_KEY_ID:-}" && -n "${SOURCE_AWS_SECRET_ACCESS_KEY:-}" ]]; then
    env AWS_ACCESS_KEY_ID="$SOURCE_AWS_ACCESS_KEY_ID" \
      AWS_SECRET_ACCESS_KEY="$SOURCE_AWS_SECRET_ACCESS_KEY" \
      aws "$@"
  else
    aws --profile "$source_profile" "$@"
  fi
}

target_aws() {
  env AWS_ACCESS_KEY_ID="$target_access_key_id" \
    AWS_SECRET_ACCESS_KEY="$target_secret_access_key" \
    AWS_SESSION_TOKEN="$target_session_token" aws "$@"
}

# The source profile retrieves the original UAT key from the management account.
source_account="$(source_aws sts get-caller-identity --query Account --output text)"
if [[ "$source_account" != "$expected_source_account" ]]; then
  echo "Refusing to read the UAT key from AWS account $source_account." >&2
  exit 1
fi

# The caller must source uat.env so writes are made in the dedicated UAT account.
target_account="$(target_aws sts get-caller-identity --query Account --output text)"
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

source_aws secretsmanager get-secret-value \
  --secret-id "$source_secret_id" --region "$region" \
  --query SecretString --output text > "$source_file"
python3 - "$source_file" <<'PY'
import base64
import pathlib
import sys

value = pathlib.Path(sys.argv[1]).read_text().strip()
value += "=" * (-len(value) % 4)
if len(base64.b64decode(value, validate=True)) != 32:
    raise SystemExit("The original UAT MFA key is not a 32-byte AES key.")
PY

if target_aws secretsmanager describe-secret --secret-id "$target_secret_id" --region "$region" >/dev/null 2>&1; then
  target_aws secretsmanager get-secret-value \
    --secret-id "$target_secret_id" --region "$region" \
    --query SecretString --output text > "$target_file"
  if cmp -s "$source_file" "$target_file"; then
    echo "The original UAT MFA key is already present in the UAT sub-account."
    exit 0
  fi
  target_aws secretsmanager put-secret-value \
    --secret-id "$target_secret_id" --secret-string "file://$source_file" --region "$region" \
    --query ARN --output text >/dev/null
  echo "Updated the UAT sub-account secret with the original UAT MFA key."
else
  target_aws secretsmanager create-secret \
    --name "$target_secret_id" \
    --description "UAT MFA encryption key for the restored Roadmap UAT database" \
    --secret-string "file://$source_file" \
    --tags Key=Environment,Value=UAT Key=ManagedBy,Value=roadmap-iac \
    --region "$region" --query ARN --output text >/dev/null
  echo "Copied the original UAT MFA key into the UAT sub-account."
fi
