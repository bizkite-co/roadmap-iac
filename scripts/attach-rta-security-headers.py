#!/usr/bin/env python3
"""Attach the IaC-managed response headers policy to the legacy RTA distribution."""

import json
import os
import subprocess
import sys


PROFILE = os.environ.get("AWS_PROFILE", "westmonroe-support")
REGION = "us-east-1"
STACK = "RoadmapProdCloudFrontStack"
DISTRIBUTION_ID = "EZFILSGT4N1HH"


def aws(*args: str) -> str:
    result = subprocess.run(
        ["aws", "--profile", PROFILE, *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"aws {' '.join(args)} failed")
    return result.stdout


def main() -> int:
    caller = json.loads(aws("sts", "get-caller-identity", "--output", "json"))
    if caller.get("Account") != "865664998993":
        raise RuntimeError(f"Refusing RTA distribution change in account {caller.get('Account')!r}")

    stacks = json.loads(aws("cloudformation", "describe-stacks", "--region", REGION,
                            "--stack-name", STACK, "--output", "json"))
    outputs = {item["OutputKey"]: item["OutputValue"]
               for item in stacks["Stacks"][0].get("Outputs", [])}
    policy_id = outputs.get("RoadmapSecurityHeadersPolicyId")
    if not policy_id:
        raise RuntimeError(f"{STACK} does not publish RoadmapSecurityHeadersPolicyId")

    distribution = json.loads(aws("cloudfront", "get-distribution-config", "--id", DISTRIBUTION_ID,
                                  "--output", "json"))
    config = distribution["DistributionConfig"]
    etag = distribution["ETag"]
    behaviors = [config["DefaultCacheBehavior"], *config.get("CacheBehaviors", {}).get("Items", [])]
    changed = False
    for behavior in behaviors:
        if behavior.get("ResponseHeadersPolicyId") != policy_id:
            behavior["ResponseHeadersPolicyId"] = policy_id
            changed = True

    if changed:
        aws("cloudfront", "update-distribution", "--id", DISTRIBUTION_ID, "--if-match", etag,
            "--distribution-config", json.dumps(config), "--output", "json")
        aws("cloudfront", "wait", "distribution-deployed", "--id", DISTRIBUTION_ID)

    result = json.loads(aws("cloudfront", "get-distribution", "--id", DISTRIBUTION_ID, "--output", "json"))
    if result["Distribution"]["Status"] != "Deployed":
        raise RuntimeError(f"RTA distribution status is {result['Distribution']['Status']}")
    print(f"RTA distribution {DISTRIBUTION_ID} uses response headers policy {policy_id}; status Deployed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyError, IndexError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
