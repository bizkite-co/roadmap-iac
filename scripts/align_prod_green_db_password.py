#!/usr/bin/env python3
"""Set only PROD-green's local MySQL app password from the PROD secret."""
from __future__ import annotations

import base64
import json
import subprocess
import tempfile
import time
from pathlib import Path

REGION = "us-west-1"
ACCOUNT = "865664998993"
ROOT = Path(__file__).resolve().parent


def aws(*args: str) -> str:
    result = subprocess.run(
        ["aws", *args, "--region", REGION, "--output", "json"],
        check=False, capture_output=True, text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "AWS CLI request failed")
    return result.stdout


def green_instance() -> str:
    identity = json.loads(aws("sts", "get-caller-identity"))
    if identity.get("Account") != ACCOUNT:
        raise RuntimeError(f"Expected PROD account {ACCOUNT}; refusing DB change.")
    response = json.loads(aws(
        "ec2", "describe-instances", "--filters",
        "Name=tag:Name,Values=PRS-PROD-GREEN", "Name=instance-state-name,Values=running",
    ))
    matches = [item["InstanceId"] for r in response["Reservations"] for item in r["Instances"]]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one running PROD-green host, found {len(matches)}.")
    return matches[0]


def run() -> None:
    instance = green_instance()
    source = base64.b64encode((ROOT / "ProdGreenDbPasswordAlign.java").read_bytes()).decode("ascii")
    classpath = "/opt/tomcat/latest/webapps/roadmap/WEB-INF/lib/*"
    remote = (
        "set -eu; d=$(mktemp -d /dev/shm/roadmap-db-align.XXXXXX); "
        "trap 'rm -rf \"$d\"' EXIT; "
        f"printf '%s' '{source}' | base64 -d > \"$d/ProdGreenDbPasswordAlign.java\"; "
        f"javac -cp '{classpath}' -d \"$d\" \"$d/ProdGreenDbPasswordAlign.java\"; "
        f"java -cp \"$d:{classpath}\" ProdGreenDbPasswordAlign >/dev/null 2>&1; "
        "echo 'Aligned and verified only PROD-green local DB account; secret value hidden.'; "
        "systemctl restart tomcat; systemctl is-active --quiet tomcat"
    )
    command = json.loads(aws(
        "ssm", "send-command", "--instance-ids", instance,
        "--document-name", "AWS-RunShellScript",
        "--comment", "Align only PROD-green local MySQL app credential from Secrets Manager",
        "--parameters", json.dumps({"commands": [remote]}),
    ))["Command"]["CommandId"]

    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        try:
            result = json.loads(aws(
                "ssm", "get-command-invocation", "--command-id", command,
                "--instance-id", instance,
            ))
        except RuntimeError:
            time.sleep(3)
            continue
        if result["Status"] == "Success":
            print(result.get("StandardOutputContent", "").strip())
            return
        if result["Status"] in {"Failed", "Cancelled", "TimedOut", "Cancelling"}:
            raise RuntimeError("SSM credential alignment failed. Secret values are redacted; inspect green Tomcat/SSM logs.")
        time.sleep(3)
    raise RuntimeError(f"SSM credential alignment timed out (command {command}).")


if __name__ == "__main__":
    run()
