#!/usr/bin/env bash
# Resolve a named environment's host without pinning PROD to a particular blue/green instance.
set -euo pipefail

environment="${1:-}"
if [[ "$environment" != prod && "$environment" != uat ]]; then
  echo "Usage: $0 prod|uat" >&2
  exit 2
fi
region="$(jq -r ".${environment}.region" stack.config.json)"
if [[ -z "$region" || "$region" == None ]]; then
  echo "No AWS region configured for $environment." >&2
  exit 1
fi

if [[ "$environment" == prod ]]; then
  filter=("Name=tag:RoadmapRole,Values=PROD-ACTIVE")
else
  instance="$(jq -r '.uat.instanceId' stack.config.json)"
  if [[ -z "$instance" || "$instance" == None ]]; then
    echo "No UAT instance ID configured." >&2
    exit 1
  fi
  printf '%s\n' "$instance"
  exit 0
fi

ids="$(aws ec2 describe-instances --region "$region" --filters "${filter[@]}" \
  'Name=instance-state-name,Values=pending,running,stopping,stopped' \
  --query 'Reservations[].Instances[].InstanceId' --output text)"
read -r -a matches <<< "$ids"
if [[ "${#matches[@]}" -ne 1 || "${matches[0]:-}" == None ]]; then
  echo "Expected one RoadmapRole=PROD-ACTIVE instance; found ${ids:-none}." >&2
  exit 1
fi
printf '%s\n' "${matches[0]}"
