#!/usr/bin/env python3
"""Read back an aged CloudTrail object without printing log contents."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import tempfile


ACCOUNT = "865664998993"
REGIONS = ("us-west-1", "us-east-1")


def aws(profile: str, *args: str, output: bool = True) -> dict | str:
    command = ["aws", "--profile", profile, *args]
    if output:
        command.extend(["--output", "json"])
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"AWS CLI failed ({' '.join(command)}): {result.stderr.strip()}")
    if not output:
        return result.stdout
    return json.loads(result.stdout)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", ""))
    args = parser.parse_args()
    if not args.profile:
        parser.error("set AWS_PROFILE or pass --profile")

    identity = aws(args.profile, "sts", "get-caller-identity")
    if identity["Account"] != ACCOUNT:
        raise RuntimeError(f"Expected AWS account {ACCOUNT}, got {identity['Account']}")

    trails = aws(args.profile, "cloudtrail", "describe-trails", "--no-include-shadow-trails", "--region", "us-west-1")["trailList"]
    candidates = [trail for trail in trails if trail.get("IsMultiRegionTrail")]
    if not candidates:
        raise RuntimeError("No multi-region CloudTrail trail found in us-west-1")
    trail = next((item for item in candidates if item["Name"] == "management-events"), candidates[0])
    status = aws(args.profile, "cloudtrail", "get-trail-status", "--name", trail["Name"], "--region", trail["HomeRegion"])
    bucket = trail["S3BucketName"]
    now = dt.datetime.now(dt.timezone.utc)
    retention_threshold = now - dt.timedelta(days=365)
    # Look at recent historical date prefixes only, avoiding a bucket-wide listing.
    object_found = None
    for offset in range(366, 401):
        day = (now - dt.timedelta(days=offset)).date()
        for region in REGIONS:
            prefix = f"AWSLogs/{ACCOUNT}/CloudTrail/{region}/{day:%Y/%m/%d}/"
            listing = aws(args.profile, "s3api", "list-objects-v2", "--bucket", bucket, "--prefix", prefix)
            for item in listing.get("Contents", []):
                modified = dt.datetime.fromisoformat(item["LastModified"].replace("Z", "+00:00"))
                if modified <= retention_threshold:
                    object_found = {**item, "region": region}
                    break
            if object_found:
                break
        if object_found:
            break
    if not object_found:
        raise RuntimeError("No CloudTrail object at least 365 days old found in the searched 35-day window")

    key = object_found["Key"]
    with tempfile.TemporaryDirectory(prefix="roadmap-cloudtrail-readback-") as temp_dir:
        target = pathlib.Path(temp_dir) / "cloudtrail-object.gz"
        metadata = aws(args.profile, "s3api", "get-object", "--bucket", bucket, "--key", key, str(target))
        retrieved_bytes = target.stat().st_size
        if retrieved_bytes != object_found["Size"] or retrieved_bytes <= 0:
            raise RuntimeError(f"Retrieved object size mismatch: listed={object_found['Size']} retrieved={retrieved_bytes}")

    result = {
        "account": identity["Account"],
        "trail": trail["Name"],
        "multi_region": trail.get("IsMultiRegionTrail", False),
        "logging": status.get("IsLogging", False),
        "latest_delivery_time": status.get("LatestDeliveryTime"),
        "latest_delivery_error": status.get("LatestDeliveryError"),
        "log_file_validation_enabled": trail.get("LogFileValidationEnabled", False),
        "archive_bucket": bucket,
        "archive_encryption": metadata.get("ServerSideEncryption"),
        "archive_object_key": key,
        "archive_object_last_modified": object_found["LastModified"],
        "archive_object_bytes": retrieved_bytes,
        "retrieval_tested_at_utc": now.isoformat(timespec="seconds"),
        "retention_days_at_least": (now - dt.datetime.fromisoformat(object_found["LastModified"].replace("Z", "+00:00"))).days,
        "retrieval": "PASS",
    }
    print(json.dumps(result, indent=2))
    if not status.get("IsLogging") or status.get("LatestDeliveryError"):
        print("CloudTrail delivery status is not healthy", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, KeyError, ValueError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
