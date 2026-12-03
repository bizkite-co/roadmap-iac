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
PROD_RP_ID = "roadmappartners.net"
PROD_ORIGIN = "https://roadmappartners.net"


def aws(*args: str) -> str:
    result = subprocess.run(
        ["aws", *args, "--region", REGION, "--output", "json"],
        check=False, capture_output=True, text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "AWS CLI request failed")
    return result.stdout


def instance_id(allow_active: bool = False, require_active: bool = False) -> str:
    identity = json.loads(aws("sts", "get-caller-identity"))
    if identity.get("Account") != ACCOUNT:
        raise RuntimeError(f"Expected PROD account {ACCOUNT}, got {identity.get('Account')}.")
    response = json.loads(aws(
        "ec2", "describe-instances", "--filters",
        "Name=tag:Name,Values=PRS-PROD-GREEN", "Name=instance-state-name,Values=running",
        "--query", "Reservations[].Instances[].{Id:InstanceId,Role:Tags[?Key==`RoadmapRole`]|[0].Value}",
    ))
    matches = response
    if len(matches) != 1:
        raise RuntimeError(f"Expected one running PRS-PROD-GREEN host, found {len(matches)}.")
    if require_active and matches[0].get("Role") != "PROD-ACTIVE":
        raise RuntimeError("Expected PRS-PROD-GREEN to be the active PROD host; refusing an in-place production rollout.")
    if matches[0].get("Role") == "PROD-ACTIVE" and not allow_active:
        raise RuntimeError("PRS-PROD-GREEN currently has RoadmapRole=PROD-ACTIVE; refusing a runtime restart on live PROD.")
    return matches[0]["Id"]


def remote_script(mode: str, env_file: str = ENV_FILE) -> str:
    cutover_ready = mode in {"cutover-ready", "cutover-ready-passkeys", "prod-active", "prod-active-passkeys"}
    production_mode = mode.startswith("prod-active")
    suppress_outbound = "false" if production_mode else "true"
    outbound_status = "enabled" if production_mode else "suppressed"
    values = {
        "MACHINE_ROLE": "PRS-PROD-GREEN",
        "MFA_ENCRYPTION_KEY_SECRET_ID": "roadmap/prod/mfa-encryption-key",
        "SUPPRESS_EMAIL_SEND": suppress_outbound,
        "SUPPRESS_SMS_SEND": suppress_outbound,
        "SUPPRESS_SNS_SEND": suppress_outbound,
        # This is environment configuration, not a credential. Make it
        # explicit because the application properties default to SANDBOX.
        "AUTHORIZE_NET_ENVIRONMENT": "PRODUCTION" if cutover_ready else "SANDBOX",
    }
    if cutover_ready:
        values["ROADMAP_DATABASE_PASSWORD_SECRET_ID"] = "roadmap/prod/mysql-password"
        values["AUTHORIZE_NET_SECRET_ID"] = "roadmap/prod/authorize-net"
        values["AUTHORIZE_NET_SECRET_REGION"] = "us-west-1"
    return f'''import os, pathlib, stat, subprocess, tempfile
path = pathlib.Path({env_file!r})
if not path.is_file():
    raise SystemExit("Tomcat environment file is missing.")
metadata = path.stat()
lines = path.read_text().splitlines()
updates = {values!r}
mode = {mode!r}
prod_rp_id = {PROD_RP_ID!r}
prod_origin = {PROD_ORIGIN!r}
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
# The image is seeded from UAT. Strip UAT WebAuthn values by default; only the
# Explicit passkey modes write the reviewed PROD RP/origin pair. The
# prod-active-passkeys mode is an in-place, maintenance-window action and
# intentionally restarts Tomcat on the live host.
profile_prefix = "SPRING_PROFILES_ACTIVE="
profile_indexes = [i for i, line in enumerate(lines) if line.startswith(profile_prefix)]
existing_profiles = []
if profile_indexes:
    first = profile_indexes[0]
    existing_profiles = [item.strip() for item in lines[first][len(profile_prefix):].split(",") if item.strip()]
    for index in reversed(profile_indexes[1:]):
        del lines[index]
existing = {{line.split("=", 1)[0]: line.split("=", 1)[1] for line in lines if "=" in line}}
has_any_passkey_setting = ("passkeys" in existing_profiles
                           or bool(existing.get("ROADMAP_WEBAUTHN_RP_ID"))
                           or bool(existing.get("ROADMAP_WEBAUTHN_ALLOWED_ORIGINS")))
if mode == "prod-active" and has_any_passkey_setting:
    if ("passkeys" not in existing_profiles
            or existing.get("ROADMAP_WEBAUTHN_RP_ID") != prod_rp_id
            or existing.get("ROADMAP_WEBAUTHN_ALLOWED_ORIGINS") != prod_origin):
        raise SystemExit("Refusing prod-active mode: WebAuthn settings are partial or not the approved PROD pair.")
enable_passkeys = mode in {"cutover-ready-passkeys", "prod-active-passkeys"} or (mode == "prod-active" and has_any_passkey_setting)
profiles = [item for item in existing_profiles if item != "passkeys"]
if enable_passkeys:
    profiles.append("passkeys")
if profiles:
    profile_value = profile_prefix + ",".join(dict.fromkeys(profiles))
    profile_line = next((i for i, line in enumerate(lines) if line.startswith(profile_prefix)), None)
    if profile_line is None:
        lines.append(profile_value)
    else:
        lines[profile_line] = profile_value
else:
    lines = [line for line in lines if not line.startswith(profile_prefix)]
for key in ("ROADMAP_WEBAUTHN_RP_ID", "ROADMAP_WEBAUTHN_ALLOWED_ORIGINS"):
    prefix = key + "="
    lines = [line for line in lines if not line.startswith(prefix)]
if enable_passkeys:
    lines.extend(["ROADMAP_WEBAUTHN_RP_ID=" + prod_rp_id,
                  "ROADMAP_WEBAUTHN_ALLOWED_ORIGINS=" + prod_origin])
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
    active_mode = mode.startswith("prod-active")
    instance = instance_id(allow_active=active_mode, require_active=active_mode)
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
    parser.add_argument("mode", choices=("test-safe", "cutover-ready", "cutover-ready-passkeys", "prod-active", "prod-active-passkeys"))
    args = parser.parse_args()
    try:
        configure(args.mode)
    except Exception as error:
        print(f"ERROR: {error}", file=os.sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
