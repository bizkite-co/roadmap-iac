#!/usr/bin/env bash
set -euo pipefail

user_id="${1:-}"
hours="${2:-24}"
if [[ ! "$user_id" =~ ^[0-9]{1,12}$ ]]; then
  echo "Usage: make get-ses-reset-events USER_ID=<numeric Roadmap user id> [HOURS=24]" >&2
  exit 2
fi
if [[ ! "$hours" =~ ^[0-9]{1,3}$ ]] || (( hours < 1 || hours > 720 )); then
  echo "HOURS must be an integer from 1 to 720." >&2
  exit 2
fi

if [[ -z "${AWS_PROFILE:-}" ]]; then
  echo "Set AWS_PROFILE=westmonroe-support to query production SES events." >&2
  exit 2
fi

start_time_ms="$(date -u -d "$hours hours ago" +%s%3N)"
aws logs filter-log-events \
  --region us-west-1 \
  --log-group-name /roadmap/prod/ses-email-events \
  --start-time "$start_time_ms" \
  --filter-pattern "\"userId\":\"$user_id\"" \
  --limit 50 \
  --query 'events[].{UTC:timestamp,Event:message}' \
  --output table
