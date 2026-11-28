#!/usr/bin/env bash
set -euo pipefail

readonly expected_account="678086717998"
readonly secret_id="roadmap/spring-modernization/mfa-encryption-key"
region="${AWS_REGION:-us-west-1}"

caller_account="$(aws sts get-caller-identity --query Account --output text)"
if [[ "$caller_account" != "$expected_account" ]]; then
  echo "Refusing to manage the Spring MFA secret in AWS account $caller_account; expected $expected_account." >&2
  exit 1
fi

if aws secretsmanager describe-secret --secret-id "$secret_id" --region "$region" >/dev/null 2>&1; then
  aws secretsmanager get-secret-value --secret-id "$secret_id" --region "$region" \
    --query SecretString --output text \
    | python3 -c 'import base64,sys; value=sys.stdin.read().strip(); key=base64.b64decode(value, validate=True); sys.exit(0 if len(key)==32 else 1)'
  echo "Spring modernization MFA key already exists and is a valid AES-256 key."
  exit 0
fi

umask 077
secret_file="$(mktemp)"
cleanup() {
  python3 -c 'from pathlib import Path; import sys; Path(sys.argv[1]).unlink(missing_ok=True)' "$secret_file"
}
trap cleanup EXIT
openssl rand -base64 32 > "$secret_file"
python3 - "$secret_file" <<'PY'
from pathlib import Path
import base64
import sys
key = base64.b64decode(Path(sys.argv[1]).read_text().strip(), validate=True)
if len(key) != 32:
    raise SystemExit("Generated key is not 32 bytes.")
PY

aws secretsmanager create-secret \
  --name "$secret_id" \
  --description "AES-256 key for isolated Spring modernization MFA testing" \
  --secret-string "file://$secret_file" \
  --tags Key=Environment,Value=SPRING-UPGRADE Key=ManagedBy,Value=roadmap-iac \
  --region "$region" \
  --query ARN --output text >/dev/null
echo "Created the isolated Spring modernization MFA encryption key in Secrets Manager."
