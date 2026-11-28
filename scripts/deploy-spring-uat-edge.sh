#!/usr/bin/env bash
set -euo pipefail

TEMPLATE="${1:-}"
ALIAS_MODE="${2:-none}"
STACK_NAME="RoadmapSpringUatEdgeStack"
REGION="${AWS_REGION:-us-west-1}"
EXPECTED_ACCOUNT="${AWS_ACCOUNT_ID:-}"

if [[ -z "$TEMPLATE" || ! -f "$TEMPLATE" ]]; then
  echo "Usage: $0 <synthesized-template.json> [true|false]" >&2
  exit 2
fi
if [[ "$ALIAS_MODE" != "none" && "$ALIAS_MODE" != "wildcard" && "$ALIAS_MODE" != "uat" ]]; then
  echo "Alias mode must be none, wildcard, or uat." >&2
  exit 2
fi
if [[ -z "$EXPECTED_ACCOUNT" ]]; then
  echo "AWS_ACCOUNT_ID is unset. Source ../roadmap-website/uat.env first." >&2
  exit 2
fi

CALLER_ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
if [[ "$CALLER_ACCOUNT" != "$EXPECTED_ACCOUNT" || "$EXPECTED_ACCOUNT" != "678086717998" ]]; then
  echo "Refusing UAT edge deployment: credentials resolve to $CALLER_ACCOUNT; expected 678086717998." >&2
  exit 1
fi

OUTPUT_TEMPLATE="$(dirname -- "$TEMPLATE")/spring-uat-edge-cloudformation.json"
python3 - "$TEMPLATE" "$OUTPUT_TEMPLATE" <<'PY'
import json
import sys

source, destination = sys.argv[1:]
with open(source, encoding='utf-8') as stream:
    template = json.load(stream)
template.get('Parameters', {}).pop('BootstrapVersion', None)
template.pop('Rules', None)
template.get('Resources', {}).pop('CDKMetadata', None)
with open(destination, 'w', encoding='utf-8') as stream:
    json.dump(template, stream, indent=2)
    stream.write('\n')
PY

aws cloudformation validate-template --region "$REGION" \
  --template-body "file://$OUTPUT_TEMPLATE" >/dev/null

if STACK_STATUS="$(aws cloudformation describe-stacks --region "$REGION" \
  --stack-name "$STACK_NAME" --query 'Stacks[0].StackStatus' --output text 2>/dev/null)"; then
  case "$STACK_STATUS" in
    ROLLBACK_COMPLETE|CREATE_FAILED)
      echo "Removing empty failed stack in $STACK_STATUS before retrying."
      aws cloudformation delete-stack --region "$REGION" --stack-name "$STACK_NAME"
      aws cloudformation wait stack-delete-complete --region "$REGION" --stack-name "$STACK_NAME"
      ;;
  esac
fi

aws cloudformation deploy --region "$REGION" \
  --stack-name "$STACK_NAME" \
  --template-file "$OUTPUT_TEMPLATE" \
  --no-fail-on-empty-changeset

aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK_NAME" \
  --query 'Stacks[0].{Status:StackStatus,Outputs:Outputs}' --output table
