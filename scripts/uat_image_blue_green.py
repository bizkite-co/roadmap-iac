#!/usr/bin/env python3
"""Build a sanitized UAT image and promote it into an isolated PROD green host.

All source-side resources remain in the UAT account. The running UAT host is
not reset or stopped. The temporary source AMI and clone are recorded in a
resume file so an interrupted run can be inspected and cleaned up safely.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REGION = "us-west-1"
PROD_BACKUP_BUCKET_REGION = "us-east-1"
EXPECTED_UAT_ACCOUNT = "678086717998"
SOURCE_TAG = "PRS-SPRING-UPGRADE"
SCRUB_TAG = "PRS-PROD-CUTOVER-SCRUB"
REPO = Path(__file__).resolve().parents[1]
WEBSITE_REPO = REPO.parent / "roadmap-website"
STATE_DEFAULT = REPO / ".state" / "uat-image-blue-green.json"


class WorkflowError(RuntimeError):
    pass


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def aws(*args: str, parse_json: bool = False) -> Any:
    result = subprocess.run(
        ["aws", *args, "--region", REGION],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode:
        raise WorkflowError(f"AWS command failed ({result.returncode}): {result.stderr.strip()}")
    output = result.stdout.strip()
    return json.loads(output) if parse_json else output


def aws_prod(*args: str, parse_json: bool = False, region: str = REGION) -> Any:
    env = os.environ.copy()
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        env.pop(name, None)
    env["AWS_PROFILE"] = "westmonroe-support"
    env["AWS_REGION"] = region
    result = subprocess.run(
        ["aws", *args, "--region", region],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    if result.returncode:
        raise WorkflowError(f"PROD AWS command failed ({result.returncode}): {result.stderr.strip()}")
    output = result.stdout.strip()
    return json.loads(output) if parse_json else output


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def timed(state: dict[str, Any], path: Path, phase: str, operation) -> Any:
    started = time.monotonic()
    started_utc = utc_now()
    print(f"[{started_utc}] BEGIN {phase}", flush=True)
    result = operation()
    elapsed = round(time.monotonic() - started, 1)
    record = {
        "started_utc": started_utc,
        "ended_utc": utc_now(),
        "elapsed_seconds": elapsed,
    }
    state.setdefault("timings", {})[phase] = record
    save_state(path, state)
    print(f"[{record['ended_utc']}] END   {phase} ({elapsed:.1f}s)", flush=True)
    return result


def identity() -> None:
    account = aws("sts", "get-caller-identity", "--query", "Account", "--output", "text")
    if account != EXPECTED_UAT_ACCOUNT:
        raise WorkflowError(f"Source profile is account {account}; expected UAT account {EXPECTED_UAT_ACCOUNT}.")


def source_instance() -> dict[str, Any]:
    instances = aws(
        "ec2", "describe-instances",
        "--filters", f"Name=tag:Name,Values={SOURCE_TAG}", "Name=instance-state-name,Values=running",
        "--query", "Reservations[].Instances[].{Id:InstanceId,Type:InstanceType,Image:ImageId,Subnet:SubnetId,Vpc:VpcId,Profile:IamInstanceProfile.Arn,SecurityGroups:SecurityGroups[].GroupId,Tags:Tags}",
        "--output", "json", parse_json=True,
    )
    if len(instances) != 1:
        raise WorkflowError(f"Expected exactly one running {SOURCE_TAG} host; found {len(instances)}.")
    instance = instances[0]
    if not instance.get("Profile") or not instance.get("SecurityGroups"):
        raise WorkflowError("Source host is missing its instance profile or security groups.")
    return instance


def wait_ssm(instance_id: str) -> None:
    for _ in range(120):
        rows = aws(
            "ssm", "describe-instance-information",
            "--filters", f"Key=InstanceIds,Values={instance_id}",
            "--query", "InstanceInformationList[].PingStatus", "--output", "json", parse_json=True,
        )
        if rows == ["Online"]:
            return
        time.sleep(5)
    raise WorkflowError(f"SSM did not report temporary clone {instance_id} Online within 10 minutes.")


def run_ssm_shell(instance_id: str, comment: str, script: str) -> None:
    command_id = aws(
        "ssm", "send-command", "--instance-ids", instance_id,
        "--document-name", "AWS-RunShellScript", "--comment", comment,
        "--parameters", json.dumps({"commands": [script]}),
        "--query", "Command.CommandId", "--output", "text",
    )
    for _ in range(120):
        try:
            result = aws(
                "ssm", "get-command-invocation", "--command-id", command_id,
                "--instance-id", instance_id, "--output", "json", parse_json=True,
            )
        except WorkflowError:
            time.sleep(3)
            continue
        status = result.get("Status")
        if status == "Success":
            return
        if status in {"Failed", "Cancelled", "TimedOut", "Cancelling"}:
            details = result.get("StandardErrorContent", "").strip()
            raise WorkflowError(f"SSM command {command_id} {status}: {details}")
        time.sleep(3)
    raise WorkflowError(f"Timed out waiting for SSM command {command_id}.")


def wait_image(image_id: str) -> None:
    aws("ec2", "wait", "image-available", "--image-ids", image_id)


def run_prepare(state_path: Path) -> None:
    identity()
    state: dict[str, Any] = json.loads(state_path.read_text()) if state_path.exists() else {}
    if state.get("phase") == "sanitized-image-ready":
        print(f"Sanitized UAT AMI is already ready: {state['sanitized_ami_id']}")
        return

    source = source_instance()
    state.update({
        "workflow": "uat-image-blue-green",
        "source_account": EXPECTED_UAT_ACCOUNT,
        "source_instance_id": source["Id"],
        "source_image_id": source["Image"],
        "region": REGION,
        "updated_utc": utc_now(),
    })
    save_state(state_path, state)

    if not state.get("source_ami_id"):
        name = f"roadmap-spring-cutover-raw-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}"
        image_id = timed(
            state, state_path, "source_ami_create_and_wait",
            lambda: aws(
                "ec2", "create-image", "--instance-id", source["Id"], "--name", name,
                "--description", "Temporary UAT-local source for a sanitized PROD cutover image",
                "--no-reboot", "--query", "ImageId", "--output", "text",
            ),
        )
        state["source_ami_id"] = image_id
        save_state(state_path, state)
        timed(state, state_path, "source_ami_available", lambda: wait_image(image_id))

    if not state.get("scrub_instance_id"):
        profile_arn = source["Profile"]
        profile_name = profile_arn.rsplit("/", 1)[-1]
        run = aws(
            "ec2", "run-instances", "--image-id", state["source_ami_id"],
            "--instance-type", source["Type"], "--subnet-id", source["Subnet"],
            "--security-group-ids", *source["SecurityGroups"],
            "--iam-instance-profile", f"Name={profile_name}",
            "--metadata-options", "HttpTokens=required,HttpEndpoint=enabled",
            "--tag-specifications",
            "ResourceType=instance,Tags=[{Key=Name,Value=PRS-SPRING-CUTOVER-SCRUB},{Key=Purpose,Value=PRS-PROD-CUTOVER-SCRUB},{Key=ManagedBy,Value=roadmap-iac}]",
            "--query", "Instances[0].InstanceId", "--output", "text",
        )
        if not re.fullmatch(r"i-[0-9a-f]+", run):
            raise WorkflowError(f"Unexpected clone instance id returned: {run}")
        state["scrub_instance_id"] = run
        save_state(state_path, state)
        timed(state, state_path, "scrub_clone_running", lambda: aws("ec2", "wait", "instance-running", "--instance-ids", run))

    clone_id = state["scrub_instance_id"]
    timed(state, state_path, "scrub_clone_ssm_online", lambda: wait_ssm(clone_id))

    if not state.get("database_sanitized"):
        def seed_clean_db():
            env = os.environ.copy()
            subprocess.run(
                [sys.executable, str(WEBSITE_REPO / "scripts/spring-upgrade/seed-local-db.py"),
                 "--reset", "--instance-id", clone_id],
                cwd=WEBSITE_REPO,
                env=env,
                check=True,
            )
        timed(state, state_path, "seed_empty_test_schema", seed_clean_db)
        state["database_sanitized"] = True
        save_state(state_path, state)

    if not state.get("runtime_logs_sanitized"):
        scrub_logs = "\n".join([
            "set -eu",
            "for service in tomcat apache2; do systemctl stop \"$service\" 2>/dev/null || true; done",
            "for directory in /opt/tomcat/latest/logs /opt/tomcat/apache-tomcat-9.0.53/logs /var/log/apache2; do",
            "  if [ -d \"$directory\" ]; then",
            "    find \"$directory\" -type f -name '*.gz' -delete",
            "    find \"$directory\" -type f -exec truncate -s 0 {} +",
            "  fi",
            "done",
            "echo 'Stopped app/web services and cleared Tomcat/Apache logs from the isolated image clone.'",
        ])
        timed(
            state, state_path, "scrub_runtime_logs",
            lambda: run_ssm_shell(clone_id, "Clear UAT app/access logs before image promotion", scrub_logs),
        )
        state["runtime_logs_sanitized"] = True
        save_state(state_path, state)

    if not state.get("sanitized_ami_id"):
        timed(
            state, state_path, "stop_scrub_clone",
            lambda: aws("ec2", "stop-instances", "--instance-ids", clone_id),
        )
        timed(
            state, state_path, "scrub_clone_stopped",
            lambda: aws("ec2", "wait", "instance-stopped", "--instance-ids", clone_id),
        )
        name = f"roadmap-spring-cutover-sanitized-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}"
        image_id = timed(
            state, state_path, "sanitized_ami_create_and_wait",
            lambda: aws(
                "ec2", "create-image", "--instance-id", clone_id, "--name", name,
                "--description", "Sanitized Spring UAT runtime; repository E2E schema only",
                "--no-reboot", "--query", "ImageId", "--output", "text",
            ),
        )
        state["sanitized_ami_id"] = image_id
        save_state(state_path, state)
        timed(state, state_path, "sanitized_ami_available", lambda: wait_image(image_id))

    state["phase"] = "sanitized-image-ready"
    state["updated_utc"] = utc_now()
    save_state(state_path, state)
    print(f"Sanitized UAT AMI ready: {state['sanitized_ami_id']}")
    print(f"Temporary scrub clone remains stopped: {clone_id}")
    print(f"State file: {state_path}")


def prod_identity() -> None:
    account = aws_prod("sts", "get-caller-identity", "--query", "Account", "--output", "text")
    if account != "865664998993":
        raise WorkflowError(f"PROD profile resolved to account {account}, expected 865664998993.")


def run_copy(state_path: Path) -> None:
    identity()
    prod_identity()
    if not state_path.exists():
        raise WorkflowError(f"Missing state file {state_path}; run prepare first.")
    state: dict[str, Any] = json.loads(state_path.read_text())
    if state.get("phase") not in ("sanitized-image-ready", "image-copied-to-prod"):
        raise WorkflowError("Refusing cross-account copy before the sanitized UAT AMI is ready.")

    key_arn = aws(
        "kms", "describe-key", "--key-id", "alias/roadmap-spring-prod-image-transfer",
        "--query", "KeyMetadata.Arn", "--output", "text",
    )
    state["transfer_key_arn"] = key_arn
    save_state(state_path, state)

    if not state.get("shared_ami_id"):
        name = f"roadmap-spring-cutover-share-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}"
        shared = timed(
            state, state_path, "uat_ami_reencrypt_for_share",
            lambda: aws(
                "ec2", "copy-image", "--source-image-id", state["sanitized_ami_id"],
                "--source-region", REGION, "--name", name,
                "--description", "Sanitized Spring UAT runtime re-encrypted for PROD account copy",
                "--encrypted", "--kms-key-id", key_arn,
                "--query", "ImageId", "--output", "text",
            ),
        )
        state["shared_ami_id"] = shared
        save_state(state_path, state)
        timed(state, state_path, "uat_share_ami_available", lambda: wait_image(shared))

    if not state.get("shared_with_prod"):
        timed(
            state, state_path, "share_ami_with_prod_account",
            lambda: aws(
                "ec2", "modify-image-attribute", "--image-id", state["shared_ami_id"],
                "--launch-permission", "Add=[{UserId=865664998993}]",
            ),
        )
        state["shared_with_prod"] = True
        save_state(state_path, state)

    if not state.get("shared_snapshot_ids"):
        snapshots = aws(
            "ec2", "describe-images", "--image-ids", state["shared_ami_id"],
            "--query", "Images[].BlockDeviceMappings[].Ebs.SnapshotId",
            "--output", "json", parse_json=True,
        )
        if not snapshots:
            raise WorkflowError("Shared sanitized AMI has no backing EBS snapshots.")
        for snapshot_id in snapshots:
            timed(
                state, state_path, f"share_sanitized_snapshot_{snapshot_id}",
                lambda snapshot_id=snapshot_id: aws(
                    "ec2", "modify-snapshot-attribute", "--snapshot-id", snapshot_id,
                    "--attribute", "createVolumePermission", "--operation-type", "add",
                    "--user-ids", "865664998993",
                ),
            )
        state["shared_snapshot_ids"] = snapshots
        save_state(state_path, state)

    if not state.get("prod_ami_id"):
        name = f"roadmap-spring-prod-green-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}"
        copied = timed(
            state, state_path, "prod_ami_copy_and_reencrypt",
            lambda: aws_prod(
                "ec2", "copy-image", "--source-image-id", state["shared_ami_id"],
                "--source-region", REGION, "--name", name,
                "--description", "PROD-owned copy of the sanitized Spring UAT test image",
                "--encrypted", "--kms-key-id", "alias/aws/ebs",
                "--query", "ImageId", "--output", "text",
            ),
        )
        state["prod_ami_id"] = copied
        save_state(state_path, state)
        timed(state, state_path, "prod_ami_available", lambda: aws_prod("ec2", "wait", "image-available", "--image-ids", copied))

    prod_image = aws_prod(
        "ec2", "describe-images", "--image-ids", state["prod_ami_id"],
        "--query", "Images[].{Id:ImageId,Owner:OwnerId,State:State,Devices:BlockDeviceMappings[].Ebs.{Encrypted:Encrypted,KmsKeyId:KmsKeyId}}",
        "--output", "json", parse_json=True,
    )
    if len(prod_image) != 1 or prod_image[0].get("Owner") != "865664998993" or prod_image[0].get("State") != "available":
        raise WorkflowError("PROD image ownership/state validation failed.")
    if not all(device.get("Encrypted") for device in prod_image[0].get("Devices", [])):
        raise WorkflowError("PROD-owned AMI contains an unencrypted EBS snapshot.")

    state["phase"] = "image-copied-to-prod"
    state["prod_image_verification"] = prod_image[0]
    state["updated_utc"] = utc_now()
    save_state(state_path, state)
    print(f"PROD-owned sanitized AMI ready: {state['prod_ami_id']}")
    print(json.dumps(prod_image[0], indent=2))


def prod_instance_by_name(name: str) -> str:
    rows = aws_prod(
        "ec2", "describe-instances",
        "--filters", f"Name=tag:Name,Values={name}", "Name=instance-state-name,Values=running",
        "--query", "Reservations[].Instances[].InstanceId", "--output", "json", parse_json=True,
    )
    if len(rows) != 1:
        raise WorkflowError(f"Expected exactly one running {name} host in PROD; found {len(rows)}.")
    return rows[0]


def prod_active_instance() -> str:
    rows = aws_prod(
        "ec2", "describe-instances",
        "--filters", "Name=tag:RoadmapRole,Values=PROD-ACTIVE", "Name=instance-state-name,Values=running",
        "--query", "Reservations[].Instances[].InstanceId", "--output", "json", parse_json=True,
    )
    if len(rows) != 1:
        raise WorkflowError(f"Expected exactly one running RoadmapRole=PROD-ACTIVE host in PROD; found {len(rows)}.")
    return rows[0]


def run_ssm_capture(instance_id: str, comment: str, script: str, timeout_seconds: int = 3600) -> str:
    command_id = aws_prod(
        "ssm", "send-command", "--instance-ids", instance_id,
        "--document-name", "AWS-RunShellScript", "--comment", comment,
        "--timeout-seconds", str(timeout_seconds),
        "--parameters", json.dumps({"commands": [script]}),
        "--query", "Command.CommandId", "--output", "text",
    )
    print(f"SSM command {command_id}: {comment}", flush=True)
    for _ in range(timeout_seconds // 3 + 1):
        try:
            result = aws_prod(
                "ssm", "get-command-invocation", "--command-id", command_id,
                "--instance-id", instance_id, "--output", "json", parse_json=True,
            )
        except WorkflowError:
            time.sleep(3)
            continue
        status = result.get("Status")
        if status == "Success":
            return result.get("StandardOutputContent", "").strip()
        if status in {"Failed", "Cancelled", "TimedOut", "Cancelling"}:
            details = result.get("StandardErrorContent", "").strip()
            raise WorkflowError(f"SSM command {command_id} {status}: {details}")
        time.sleep(3)
    raise WorkflowError(f"Timed out waiting for SSM command {command_id}.")


def run_green_database_sync(state_path: Path) -> None:
    """Copy a consistent PROD DB dump through encrypted S3 into the PROD green host."""
    prod_identity()
    if not state_path.exists():
        raise WorkflowError(f"Missing state file {state_path}; run prepare and copy first.")
    state: dict[str, Any] = json.loads(state_path.read_text())
    if state.get("phase") != "image-copied-to-prod":
        raise WorkflowError("Refusing DB sync before a verified, PROD-owned AMI exists.")
    source_id = prod_active_instance()
    green_id = prod_instance_by_name("PRS-PROD-GREEN")
    bucket = "prs-prod-backups"
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    key = f"db/green-candidate/prs_dev-{stamp}.sql.gz"
    state.update({"prod_db_source_instance_id": source_id, "green_db_target_instance_id": green_id})
    save_state(state_path, state)

    dump_script = "\n".join([
        "set -eu",
        "umask 077",
        "raw=$(mktemp /var/tmp/roadmap-green-db-XXXXXX.sql)",
        "tmp=$(mktemp /var/tmp/roadmap-green-db-XXXXXX.sql.gz)",
        "trap 'rm -f \"$raw\" \"$tmp\"' EXIT",
        "non_innodb=$(mysql --defaults-file=/etc/mysql/debian.cnf -NBe \"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='prs_dev' AND table_type='BASE TABLE' AND engine <> 'InnoDB'\")",
        "test \"$non_innodb\" = 0 || { echo 'Refusing online snapshot: PROD contains non-InnoDB tables.' >&2; exit 1; }",
        "mysqldump --defaults-file=/etc/mysql/debian.cnf --single-transaction --routines --triggers --events --add-drop-database --databases prs_dev > \"$raw\"",
        "gzip -1 < \"$raw\" > \"$tmp\"",
        "gzip -t \"$tmp\"",
        f"aws s3 cp \"$tmp\" s3://{bucket}/{key} --region {PROD_BACKUP_BUCKET_REGION} --only-show-errors",
        f"echo {key}",
    ])
    uploaded_key = ""
    try:
        output = timed(state, state_path, "prod_consistent_database_dump", lambda: run_ssm_capture(
            source_id, "Create encrypted, consistent PROD DB copy for green candidate", dump_script,
        ))
        uploaded_key = output.splitlines()[-1] if output else ""
        if uploaded_key != key:
            raise WorkflowError("PROD dump command did not return the expected staging object key.")

        metadata = aws_prod(
            "s3api", "head-object", "--bucket", bucket, "--key", key,
            "--query", "{Encryption:ServerSideEncryption,Key: SSEKMSKeyId}",
            "--output", "json", parse_json=True, region=PROD_BACKUP_BUCKET_REGION,
        )
        expected_kms_key = "arn:aws:kms:us-east-1:865664998993:key/498c50f6-7d4f-4c1c-bd0f-58a7b72e5586"
        if metadata.get("Encryption") != "aws:kms" or metadata.get("Key") != expected_kms_key:
            raise WorkflowError("Staged PROD DB copy is not encrypted with the configured backup KMS key.")

        # The sanitized UAT image does not include AWS CLI. Use a short-lived
        # signed URL for the candidate's curl download instead of adding AWS or
        # KMS permissions to the candidate instance role.
        download_url = aws_prod(
            "s3", "presign", f"s3://{bucket}/{key}", "--expires-in", "900",
            region=PROD_BACKUP_BUCKET_REGION,
        )

        restore_script = "\n".join([
            "set -eu",
            "umask 077",
            "tmp=$(mktemp /var/tmp/roadmap-green-db-XXXXXX.sql.gz)",
            "sql=$(mktemp /var/tmp/roadmap-green-db-XXXXXX.sql)",
            "restart_tomcat() { systemctl start tomcat || true; rm -f \"$tmp\" \"$sql\"; }",
            "trap restart_tomcat EXIT",
            f"curl --fail --silent --show-error --location {shlex.quote(download_url)} --output \"$tmp\"",
            "gzip -t \"$tmp\"",
            "systemctl stop tomcat || true",
            "gzip -dc \"$tmp\" > \"$sql\"",
            "mysql --defaults-file=/etc/mysql/debian.cnf < \"$sql\"",
            "users=$(mysql --defaults-file=/etc/mysql/debian.cnf -NBe 'SELECT COUNT(*) FROM prs_dev.users')",
            "case \"$users\" in ''|*[!0-9]*) echo 'Restored users table could not be queried.' >&2; exit 1;; esac",
            "echo green_database_restore=success",
        ])
        output = timed(state, state_path, "restore_prod_database_to_green", lambda: run_ssm_capture(
            green_id, "Replace only the isolated green database with the PROD copy", restore_script,
        ))
        state["green_database_restore_result"] = output
        state["green_database_source_key"] = key
        save_state(state_path, state)
    finally:
        # The staged dump contains customer data. Remove it after success or failure.
        try:
            aws_prod("s3", "rm", f"s3://{bucket}/{key}", "--only-show-errors", region=PROD_BACKUP_BUCKET_REGION)
            state["green_database_staging_object_deleted"] = True
        except WorkflowError as error:
            state["green_database_staging_object_deleted"] = False
            state["green_database_staging_cleanup_error"] = str(error)
        state["updated_utc"] = utc_now()
        save_state(state_path, state)
    print(f"Restored PROD database copy to green instance {green_id}; temporary encrypted S3 object deleted.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "prepare", "copy", "sync-db"))
    parser.add_argument("--state-file", type=Path, default=STATE_DEFAULT)
    args = parser.parse_args()
    try:
        if args.command == "sync-db":
            run_green_database_sync(args.state_file)
            return 0
        identity()
        source = source_instance()
        if args.command == "plan":
            print(json.dumps({
                "workflow": "uat-image-blue-green",
                "source_account": EXPECTED_UAT_ACCOUNT,
                "source_instance": source,
                "state_file": str(args.state_file),
                "actions": [
                    "Create a no-reboot source AMI inside UAT.",
                    "Launch a tagged temporary UAT clone.",
                    "Replace only the clone's local DB with the empty repository E2E schema.",
                    "Stop the clone and create the sanitized shareable AMI.",
                ],
            }, indent=2))
            return 0
        if args.command == "prepare":
            run_prepare(args.state_file)
        elif args.command == "copy":
            run_copy(args.state_file)
        else:
            raise WorkflowError(f"Unsupported command {args.command}.")
        return 0
    except (WorkflowError, subprocess.CalledProcessError, OSError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
