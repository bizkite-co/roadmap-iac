#!/usr/bin/env bash
set -euo pipefail

TEMPLATE="${1:-}"
STACK_NAME="RoadmapSpringProdGreenHostStack"
EXPECTED_ACCOUNT="865664998993"
AWS_REGION="${AWS_REGION:-us-west-1}"

if [[ -z "$TEMPLATE" || ! -f "$TEMPLATE" ]]; then
  echo "Usage: AWS_PROFILE=westmonroe-support $0 <synthesized-template.json>" >&2
  exit 2
fi

CALLER_ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
if [[ "$CALLER_ACCOUNT" != "$EXPECTED_ACCOUNT" ]]; then
  echo "Refusing green host deployment: caller account $CALLER_ACCOUNT is not PROD $EXPECTED_ACCOUNT." >&2
  exit 1
fi

TEMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TEMP_DIR"' EXIT
python3 - "$TEMPLATE" "$TEMP_DIR/template.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    template = json.load(source)
template.get("Parameters", {}).pop("BootstrapVersion", None)
template.pop("Rules", None)
template.get("Resources", {}).pop("CDKMetadata", None)
with open(sys.argv[2], "w", encoding="utf-8") as destination:
    json.dump(template, destination, indent=2)
    destination.write("\n")
PY

aws cloudformation validate-template --region "$AWS_REGION" \
  --template-body "file://$TEMP_DIR/template.json" >/dev/null
aws cloudformation deploy --region "$AWS_REGION" --stack-name "$STACK_NAME" \
  --template-file "$TEMP_DIR/template.json" --capabilities CAPABILITY_NAMED_IAM \
  --no-fail-on-empty-changeset
aws cloudformation describe-stacks --region "$AWS_REGION" --stack-name "$STACK_NAME" \
  --query 'Stacks[0].{Status:StackStatus,Instance:Outputs[?OutputKey==`GreenInstanceId`].OutputValue|[0],TargetGroup:Outputs[?OutputKey==`GreenTargetGroupArn`].OutputValue|[0]}' \
  --output table
