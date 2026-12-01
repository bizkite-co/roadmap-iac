#!/usr/bin/env python3
"""Idempotently configure the isolated PROD-green host through SSM."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import time

REGION = "us-west-1"
ACCOUNT = "865664998993"
ENV_FILE = "/etc/default/roadmap-spring-upgrade"


def aws(*args: str) -> str:
    result = subprocess.run(
        ["aws", *args, "--region", REGION, "--output", "json"],
        check=False, capture_output=True, text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "AWS CLI request failed")
    return result.stdout


def instance_id() -> str:
    identity = json.loads(aws("sts", "get-caller-identity"))
    if identity.get("Account") != ACCOUNT:
        raise RuntimeError(f"Expected PROD account {ACCOUNT}, got {identity.get('Account')}.")
    response = json.loads(aws(
        "ec2", "describe-instances", "--filters",
        "Name=tag:Name,Values=PRS-PROD-GREEN", "Name=instance-state-name,Values=running",
    ))
    matches = [
        item["InstanceId"]
        for reservation in response["Reservations"]
        for item in reservation["Instances"]
    ]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one running PRS-PROD-GREEN host, found {len(matches)}.")
    return matches[0]


def remote_script(mode: str) -> str:
    cutover_ready = mode in {"cutover-ready", "prod-active"}
    suppress_outbound = "false" if mode == "prod-active" else "true"
    outbound_status = "enabled" if mode == "prod-active" else "suppressed"
    values = {
        "MACHINE_ROLE": "PRS-PROD-GREEN",
        "MFA_ENCRYPTION_KEY_SECRET_ID": "roadmap/prod/mfa-encryption-key",
        "SUPPRESS_EMAIL_SEND": suppress_outbound,
        "SUPPRESS_SMS_SEND": suppress_outbound,
        "SUPPRESS_SNS_SEND": suppress_outbound,
    }
    if cutover_ready:
        values["ROADMAP_DATABASE_PASSWORD_SECRET_ID"] = "roadmap/prod/mysql-password"
        values["AUTHORIZE_NET_SECRET_ID"] = "roadmap/prod/authorize-net"
        values["AUTHORIZE_NET_SECRET_REGION"] = "us-west-1"
    return f'''import os, pathlib, stat, subprocess, tempfile
path = pathlib.Path({ENV_FILE!r})
if not path.is_file():
    raise SystemExit("Tomcat environment file is missing.")
metadata = path.stat()
lines = path.read_text().splitlines()
updates = {values!r}
for key, value in updates.items():
    prefix = key + "="
    replacement = prefix + value
    indexes = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    if indexes:
        first = indexes[0]
        lines[first] = replacement
        for index in reversed(indexes[1:]):
            del lines[index]
    else:
        lines.append(replacement)
# The image is seeded from UAT and may carry its opt-in WebAuthn profile.
# PROD passkeys are a separate rollout; never inherit UAT's RP settings.
profile_prefix = "SPRING_PROFILES_ACTIVE="
profile_indexes = [i for i, line in enumerate(lines) if line.startswith(profile_prefix)]
if profile_indexes:
    first = profile_indexes[0]
    profiles = [item.strip() for item in lines[first][len(profile_prefix):].split(",")
                if item.strip() and item.strip() != "passkeys"]
    if profiles:
        lines[first] = profile_prefix + ",".join(profiles)
    else:
        del lines[first]
    for index in reversed(profile_indexes[1:]):
        del lines[index]
for key in ("ROADMAP_WEBAUTHN_RP_ID", "ROADMAP_WEBAUTHN_ALLOWED_ORIGINS"):
    prefix = key + "="
    lines = [line for line in lines if not line.startswith(prefix)]
content = "\\n".join(lines) + "\\n"
if content != path.read_text():
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=".roadmap-env-")
    try:
        with os.fdopen(fd, "w") as output:
            output.write(content)
        os.chmod(temporary, stat.S_IMODE(metadata.st_mode))
        os.chown(temporary, metadata.st_uid, metadata.st_gid)
        os.replace(temporary, path)
        subprocess.run(["systemctl", "restart", "tomcat"], check=True)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
subprocess.run(["systemctl", "is-active", "--quiet", "tomcat"], check=True)
print("PROD-green runtime settings applied; outbound email, SMS, and SNS are {outbound_status}.")
'''


def configure(mode: str) -> None:
    instance = instance_id()
    script = remote_script(mode)
    command = "sudo python3 - <<'PY'\n" + script + "\nPY"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".json") as params:
        json.dump({"commands": [command]}, params)
        params.flush()
        command_id = json.loads(aws(
            "ssm", "send-command", "--instance-ids", instance,
            "--document-name", "AWS-RunShellScript",
            "--comment", f"Configure isolated PROD-green runtime ({mode})",
            "--parameters", f"file://{params.name}",
        ))["Command"]["CommandId"]

    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        try:
            invocation = json.loads(aws(
                "ssm", "get-command-invocation", "--command-id", command_id,
                "--instance-id", instance,
            ))
        except RuntimeError:
            time.sleep(3)
            continue
        status = invocation["Status"]
        if status == "Success":
            print(invocation.get("StandardOutputContent", "").strip())
            return
        if status in {"Failed", "Cancelled", "TimedOut", "Cancelling"}:
            detail = invocation.get("StandardErrorContent", "").strip()
            raise RuntimeError(f"SSM runtime configuration {status}: {detail or 'no host output'}")
        time.sleep(3)
    raise RuntimeError(f"SSM runtime configuration timed out (command {command_id}).")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("test-safe", "cutover-ready", "prod-active"))
    args = parser.parse_args()
    try:
        configure(args.mode)
    except Exception as error:
        print(f"ERROR: {error}", file=os.sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
