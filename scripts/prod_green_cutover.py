#!/usr/bin/env python3
"""Guarded PROD green cutover and database-aware rollback for the local-MySQL hosts."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REGION = "us-west-1"
ACCOUNT = "865664998993"
GREEN_STACK = "RoadmapSpringProdGreenHostStack"
LISTENER = "arn:aws:elasticloadbalancing:us-west-1:865664998993:listener/app/roadmap-prod-origin/7d58f577938979e6/8c1931789c79935b"
BACKUP_BUCKET = "prs-prod-backups"
BACKUP_REGION = "us-east-1"
BACKUP_KEY_ARN = "arn:aws:kms:us-east-1:865664998993:key/498c50f6-7d4f-4c1c-bd0f-58a7b72e5586"
BLUE_TAG = "PRS-PROD"
ROLE_TAG = "RoadmapRole"
ACTIVE_ROLE = "PROD-ACTIVE"
STANDBY_ROLE = "PROD-STANDBY"
STATE = Path(".state/prod-green-cutover.json")


class CutoverError(RuntimeError):
    pass


def aws(*args: str, json_output: bool = False, region: str = REGION):
    env = os.environ.copy()
    env.pop("AWS_ACCESS_KEY_ID", None)
    env.pop("AWS_SECRET_ACCESS_KEY", None)
    env.pop("AWS_SESSION_TOKEN", None)
    env["AWS_PROFILE"] = "westmonroe-support"
    env["AWS_REGION"] = region
    result = subprocess.run(["aws", *args, "--region", region], env=env, text=True,
                            capture_output=True, check=False)
    if result.returncode:
        raise CutoverError(result.stderr.strip() or f"aws {args[0]} failed")
    value = result.stdout.strip()
    return json.loads(value) if json_output else value


def account_check() -> None:
    account = aws("sts", "get-caller-identity", "--query", "Account", "--output", "text")
    if account != ACCOUNT:
        raise CutoverError(f"Expected PROD account {ACCOUNT}, got {account}.")


def outputs() -> dict[str, str]:
    rows = aws("cloudformation", "describe-stacks", "--stack-name", GREEN_STACK,
               "--query", "Stacks[0].Outputs", "--output", "json", json_output=True)
    result = {row["OutputKey"]: row["OutputValue"] for row in rows}
    required = {"GreenInstanceId", "GreenTargetGroupArn", "ProdAlbListenerArn",
                "ProductionIntegrationsEnabled"}
    missing = required - result.keys()
    if missing:
        raise CutoverError("Green stack must be redeployed from current IaC; missing outputs: " + ", ".join(sorted(missing)))
    if result["ProductionIntegrationsEnabled"] != "true":
        raise CutoverError("Green role lacks production integrations; deploy with SPRING_PROD_GREEN_ENABLE_PROD_PERMISSIONS=true first.")
    return result


def running_instance(tag: str) -> str:
    rows = aws("ec2", "describe-instances", "--filters", f"Name=tag:Name,Values={tag}",
               "Name=instance-state-name,Values=running", "--query",
               "Reservations[].Instances[].InstanceId", "--output", "json", json_output=True)
    if len(rows) != 1:
        raise CutoverError(f"Expected one running {tag} EC2 instance, found {len(rows)}.")
    return rows[0]


def listener_target() -> str:
    actions = aws("elbv2", "describe-listeners", "--listener-arns", LISTENER,
                  "--query", "Listeners[0].DefaultActions", "--output", "json", json_output=True)
    action = actions[0]
    if action.get("TargetGroupArn"):
        return action["TargetGroupArn"]
    groups = action.get("ForwardConfig", {}).get("TargetGroups", [])
    if not groups:
        raise CutoverError("PROD HTTPS listener has no default target group.")
    return max(groups, key=lambda group: group.get("Weight", 1))["TargetGroupArn"]


def weighted_listener_action(primary: str, standby: str) -> str:
    return json.dumps([{
        "Type": "forward",
        "ForwardConfig": {
            "TargetGroups": [
                {"TargetGroupArn": primary, "Weight": 100},
                {"TargetGroupArn": standby, "Weight": 0},
            ]
        },
    }])


def target_health(group: str, instance: str) -> str:
    value = aws("elbv2", "describe-target-health", "--target-group-arn", group,
                "--query", f"TargetHealthDescriptions[?Target.Id==`{instance}`].TargetHealth.State|[0]",
                "--output", "text")
    return value


def set_role_tags(active: str, standby: str) -> None:
    """Mark the listener's active instance without changing CodeDeploy Name tags."""
    if active == standby:
        raise CutoverError("Active and standby PROD instance IDs must differ.")
    tagged = aws("ec2", "describe-instances", "--filters",
                 f"Name=tag:{ROLE_TAG},Values={ACTIVE_ROLE},{STANDBY_ROLE}",
                 "--query", "Reservations[].Instances[].InstanceId", "--output", "json",
                 json_output=True)
    stale = sorted(set(tagged) - {active, standby})
    if stale:
        aws("ec2", "delete-tags", "--resources", *stale, "--tags", f"Key={ROLE_TAG}")
    aws("ec2", "create-tags", "--resources", active, "--tags",
        f"Key={ROLE_TAG},Value={ACTIVE_ROLE}")
    aws("ec2", "create-tags", "--resources", standby, "--tags",
        f"Key={ROLE_TAG},Value={STANDBY_ROLE}")


def reconcile_role_tags() -> tuple[str, str]:
    """Derive active/standby from the live listener and repair role tags."""
    account_check()
    out = outputs()
    green = out["GreenInstanceId"]
    blue = running_instance(BLUE_TAG)
    current_group = listener_target()
    if current_group == out["GreenTargetGroupArn"]:
        active, standby = green, blue
    else:
        descriptions = aws("elbv2", "describe-target-groups", "--target-group-arns", current_group,
                           "--query", "TargetGroups[0].TargetGroupName", "--output", "text")
        if descriptions != "roadmap-prod-origin":
            raise CutoverError(f"Listener target group {descriptions!r} is not a recognized PROD group.")
        # The legacy blue instance is registered in the existing origin group.
        if target_health(current_group, blue) != "healthy":
            raise CutoverError("Listener points to the legacy blue target group, but blue is not healthy.")
        active, standby = blue, green
    if target_health(current_group, active) != "healthy":
        raise CutoverError(f"Listener's active instance {active} is not healthy in {current_group}.")
    set_role_tags(active, standby)
    return active, standby


def ssm(instance: str, comment: str, script: str, timeout: int = 900) -> str:
    command = aws("ssm", "send-command", "--instance-ids", instance,
                  "--document-name", "AWS-RunShellScript", "--comment", comment,
                  "--timeout-seconds", str(timeout), "--parameters",
                  json.dumps({"commands": [script]}), "--query", "Command.CommandId", "--output", "text")
    for _ in range(timeout // 3 + 1):
        try:
            result = aws("ssm", "get-command-invocation", "--command-id", command,
                         "--instance-id", instance, "--output", "json", json_output=True)
        except CutoverError:
            time.sleep(3)
            continue
        if result["Status"] == "Success":
            return result.get("StandardOutputContent", "").strip()
        if result["Status"] in {"Failed", "Cancelled", "TimedOut", "Cancelling"}:
            raise CutoverError(f"SSM {command} on {instance}: {result.get('StandardErrorContent', '').strip()}")
        time.sleep(3)
    raise CutoverError(f"Timed out waiting for SSM command {command} on {instance}.")


JAVA_HELPER = r'''import java.nio.file.Files;
import java.nio.file.Path;
import software.amazon.awssdk.core.sync.RequestBody;
import software.amazon.awssdk.core.sync.ResponseTransformer;
import software.amazon.awssdk.regions.Region;
import software.amazon.awssdk.services.s3.S3Client;
import software.amazon.awssdk.services.s3.model.GetObjectRequest;
import software.amazon.awssdk.services.s3.model.PutObjectRequest;
import software.amazon.awssdk.services.s3.model.ServerSideEncryption;
public class RoadmapDbS3Transfer {
  public static void main(String[] a) throws Exception {
    if (a.length != 6) throw new IllegalArgumentException("mode region bucket key file kmsKey");
    try (S3Client s3 = S3Client.builder().region(Region.of(a[1])).build()) {
      if (a[0].equals("put")) {
        s3.putObject(PutObjectRequest.builder().bucket(a[2]).key(a[3])
          .serverSideEncryption(ServerSideEncryption.AWS_KMS).ssekmsKeyId(a[5]).build(), RequestBody.fromFile(Path.of(a[4])));
      } else if (a[0].equals("get")) {
        Files.deleteIfExists(Path.of(a[4]));
        s3.getObject(GetObjectRequest.builder().bucket(a[2]).key(a[3]).build(), ResponseTransformer.toFile(Path.of(a[4])));
      } else throw new IllegalArgumentException("mode must be put or get");
    }
    System.out.println("DB_S3_TRANSFER_OK");
  }
}'''


def transfer_command(mode: str, key: str, path: str) -> str:
    import base64
    encoded = base64.b64encode(JAVA_HELPER.encode()).decode()
    app = "/opt/tomcat/latest/webapps/roadmap/WEB-INF/lib/*"
    return ("set -eu; d=$(mktemp -d); trap 'rm -rf \"$d\"' EXIT; "
            f"printf '%s' '{encoded}' | base64 -d > \"$d/RoadmapDbS3Transfer.java\"; "
            f"javac -cp '{app}' -d \"$d\" \"$d/RoadmapDbS3Transfer.java\"; "
            f"java -cp \"$d:{app}\" RoadmapDbS3Transfer {mode} {BACKUP_REGION} {BACKUP_BUCKET} {key} {path} {BACKUP_KEY_ARN}")


def table_reconciliation_hash(instance: str) -> str:
    script = r'''set -eu
tables=$(mktemp /var/tmp/roadmap-tables-XXXXXX)
rows=$(mktemp /var/tmp/roadmap-rows-XXXXXX)
trap 'rm -f "$tables" "$rows"' EXIT
mysql --defaults-file=/etc/mysql/debian.cnf -NBe "SHOW TABLES FROM prs_dev" > "$tables"
: > "$rows"
while IFS= read -r t; do
  n=$(mysql --defaults-file=/etc/mysql/debian.cnf -NBe "SELECT COUNT(*) FROM prs_dev.\`$t\`")
  checksum=$(mysql --defaults-file=/etc/mysql/debian.cnf -NBe "CHECKSUM TABLE prs_dev.\`$t\`" | awk -F '\t' 'NF == 2 {print $2}')
  if [ -z "$checksum" ] || [ "$checksum" = NULL ]; then
    echo "No table checksum returned for prs_dev.$t" >&2
    exit 1
  fi
  printf '%s\t%s\t%s\n' "$t" "$n" "$checksum" >> "$rows"
done < "$tables"
sort "$rows" | sha256sum | awk '{print $1}' '''
    output = ssm(instance, "Hash table row counts for DB sync verification", script)
    value = output.splitlines()[-1] if output else ""
    if len(value) != 64:
        raise CutoverError(f"Could not calculate table reconciliation digest on {instance}.")
    return value


def sync_database(source: str, target: str, label: str) -> None:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    key = f"db/green-cutover/{label}-{stamp}.sql.gz"
    sql_path = f"/var/tmp/roadmap-{label}-{stamp}.sql"
    gz_path = sql_path + ".gz"
    tables_path = f"/var/tmp/roadmap-tables-{label}-{stamp}.txt"
    rows_path = f"/var/tmp/roadmap-rows-{label}-{stamp}.txt"
    dump = "\n".join([
        "set -eu; umask 077; systemctl stop tomcat",
        f"trap 'rm -f {sql_path} {gz_path} {tables_path} {rows_path}' EXIT",
        f"mysqldump --defaults-file=/etc/mysql/debian.cnf --single-transaction --routines --triggers --events --add-drop-database --databases prs_dev > {sql_path}",
        f"gzip -1 < {sql_path} > {gz_path}; gzip -t {gz_path}; rm -f {sql_path}",
        "mysql --defaults-file=/etc/mysql/debian.cnf -NBe \"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='prs_dev' AND table_type='BASE TABLE' AND engine <> 'InnoDB'\" | grep -qx 0",
        f"{transfer_command('put', key, gz_path)} >/dev/null 2>&1",
        f"mysql --defaults-file=/etc/mysql/debian.cnf -NBe 'SHOW TABLES FROM prs_dev' > {tables_path}; : > {rows_path}",
        "while IFS= read -r t; do",
        "  n=$(mysql --defaults-file=/etc/mysql/debian.cnf -NBe \"SELECT COUNT(*) FROM prs_dev.\\`$t\\`\")",
        "  checksum=$(mysql --defaults-file=/etc/mysql/debian.cnf -NBe \"CHECKSUM TABLE prs_dev.\\`$t\\`\" | awk -F '\\t' 'NF == 2 {print $2}')",
        "  if [ -z \"$checksum\" ] || [ \"$checksum\" = NULL ]; then echo \"No table checksum returned for prs_dev.$t\" >&2; exit 1; fi",
        "  printf '%s\\t%s\\t%s\\n' \"$t\" \"$n\" \"$checksum\" >> " + rows_path,
        f"done < {tables_path}",
        f"digest=$(sort {rows_path} | sha256sum | awk '{{print $1}}'); rm -f {gz_path}; echo DB_TABLE_RECONCILIATION_SHA256=$digest",
    ])
    synchronized = False
    try:
        source_output = ssm(source, f"Pause {label} writers and export local MySQL database", dump, timeout=1800)
        expected = next((line.split("=", 1)[1] for line in source_output.splitlines() if line.startswith("DB_TABLE_RECONCILIATION_SHA256=")), "")
        if len(expected) != 64:
            raise CutoverError(f"{label} DB export did not return a table reconciliation digest.")
        meta = aws("s3api", "head-object", "--bucket", BACKUP_BUCKET, "--key", key,
                   "--query", "{Encryption:ServerSideEncryption,Key:SSEKMSKeyId}", "--output", "json",
                   json_output=True, region=BACKUP_REGION)
        if meta.get("Encryption") != "aws:kms" or meta.get("Key") != BACKUP_KEY_ARN:
            raise CutoverError("DB handoff object is not encrypted with the PROD backup KMS key.")
        restore = "\n".join([
            "set -eu; umask 077; systemctl stop tomcat || true",
            f"tmp=$(mktemp /var/tmp/roadmap-restore-XXXXXX.sql.gz); trap 'rm -f \"$tmp\"' EXIT",
            transfer_command("get", key, "$tmp") + " >/dev/null 2>&1",
            "gzip -t \"$tmp\"",
            "if ! gzip -dc \"$tmp\" | mysql --defaults-file=/etc/mysql/debian.cnf >/dev/null 2>&1; then echo DB_IMPORT_FAILED >&2; exit 1; fi",
            "echo DB_IMPORT_OK",
        ])
        result = ssm(target, f"Restore {label} DB onto the stopped target host", restore, timeout=1800)
        if "DB_IMPORT_OK" not in result:
            raise CutoverError("Target DB import did not report success.")
        actual = table_reconciliation_hash(target)
        if actual != expected:
            raise CutoverError(f"DB table reconciliation digest differs ({expected} != {actual}).")
        print(f"Database sync verified ({label}); row-count/table-checksum SHA-256 {actual}.")
        synchronized = True
    finally:
        if synchronized:
            try:
                aws("s3", "rm", f"s3://{BACKUP_BUCKET}/{key}", "--only-show-errors", region=BACKUP_REGION)
            except CutoverError:
                print(f"WARNING: encrypted handoff object remains at s3://{BACKUP_BUCKET}/{key}", file=sys.stderr)
        else:
            print(f"WARNING: sync did not complete; retaining encrypted recovery object at s3://{BACKUP_BUCKET}/{key}", file=sys.stderr)


def wait_healthy(group: str, instance: str, timeout: int = 300) -> None:
    for _ in range(timeout // 5):
        if target_health(group, instance) == "healthy":
            return
        time.sleep(5)
    raise CutoverError(f"Target {instance} did not become healthy in {group}.")


def preflight() -> tuple[dict[str, str], str, str, str]:
    account_check()
    out = outputs()
    green = out["GreenInstanceId"]
    blue = running_instance(BLUE_TAG)
    blue_group = listener_target()
    if out["ProdAlbListenerArn"] != LISTENER:
        raise CutoverError("Green stack listener output does not match the expected PROD HTTPS listener.")
    if blue_group == out["GreenTargetGroupArn"]:
        raise CutoverError("PROD listener already points to green; use the post-switch check or rollback command.")
    if target_health(blue_group, blue) != "healthy":
        raise CutoverError("Current blue PROD target is not healthy.")
    if target_health(out["GreenTargetGroupArn"], green) != "healthy":
        raise CutoverError("Green candidate is not healthy.")
    for url in ("https://green-candidate.roadmappartners.net/roadmap/login.html",):
        code = subprocess.check_output(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "20", url], text=True)
        if code != "200":
            raise CutoverError(f"Candidate smoke URL returned HTTP {code}: {url}")
    # Require the external DB credential identifier in the systemd environment
    # before changing traffic. The secret value is never read or printed here.
    passkeys_expected = os.environ.get("PROD_GREEN_ENABLE_PASSKEYS", "false").lower() == "true"
    check = f"python3 - <<'PY'\nfrom pathlib import Path\np=Path('/etc/default/roadmap-spring-upgrade')\nlines=p.read_text().splitlines()\nvalues={{line.split('=',1)[0]:line.split('=',1)[1] for line in lines if '=' in line}}\nprofiles=[x.strip() for x in values.get('SPRING_PROFILES_ACTIVE','').split(',')]\npasskeys_configured=('passkeys' in profiles and values.get('ROADMAP_WEBAUTHN_RP_ID') == 'roadmappartners.net' and values.get('ROADMAP_WEBAUTHN_ALLOWED_ORIGINS') == 'https://roadmappartners.net')\nany_passkey_setting=('passkeys' in profiles or values.get('ROADMAP_WEBAUTHN_RP_ID') or values.get('ROADMAP_WEBAUTHN_ALLOWED_ORIGINS'))\nif {passkeys_expected!r} and not passkeys_configured:\n    raise SystemExit('The PROD passkey release was requested but the approved RP/origin settings are not complete.')\nif not {passkeys_expected!r} and any_passkey_setting:\n    raise SystemExit('Passkey settings are present but the PROD passkey release was not requested.')\nrequired={{'ROADMAP_DATABASE_PASSWORD_SECRET_ID':'roadmap/prod/mysql-password','AUTHORIZE_NET_SECRET_ID':'roadmap/prod/authorize-net','AUTHORIZE_NET_SECRET_REGION':'us-west-1','AUTHORIZE_NET_ENVIRONMENT':'PRODUCTION','SUPPRESS_EMAIL_SEND':'true','SUPPRESS_SMS_SEND':'true','SUPPRESS_SNS_SEND':'true'}}\nif any(values.get(key) != expected for key, expected in required.items()):\n    raise SystemExit('Green candidate runtime settings are incomplete.')\nprint('CUTOVER_RUNTIME_CONFIG_OK')\nPY"
    if "CUTOVER_RUNTIME_CONFIG_OK" not in ssm(green, "Verify non-secret green cutover runtime settings", check):
        raise CutoverError("Green runtime DB secret, production Authorize.Net mode, or pre-cutover outbound suppression is not configured.")
    return out, blue, green, blue_group


def run_candidate_acceptance() -> None:
    """Run the complete green E2E suite before permitting the PROD listener switch."""
    default_website = Path(__file__).resolve().parents[2] / "roadmap-website"
    website = Path(os.environ.get("ROADMAP_WEBSITE_DIR", str(default_website))).resolve()
    runner = website / "scripts" / "run_prod_green_e2e.sh"
    if not runner.is_file():
        raise CutoverError(
            "The PROD cutover requires the roadmap-website checkout and its green E2E runner. "
            "Set ROADMAP_WEBSITE_DIR to that checkout."
        )

    env = os.environ.copy()
    env["AWS_PROFILE"] = "westmonroe-support"
    env["AWS_REGION"] = REGION
    if os.environ.get("PROD_GREEN_ENABLE_PASSKEYS", "false").lower() == "true":
        env["E2E_PASSKEYS_ENABLED"] = "true"
    print("Running required full PROD-green Playwright acceptance suite before cutover confirmation.")
    print("Any failed or skipped test blocks cutover; no listener or DB changes have been made yet.")
    result = subprocess.run(["bash", str(runner)], cwd=website, env=env, check=False)
    if result.returncode != 0:
        raise CutoverError(
            f"PROD-green acceptance suite failed (exit {result.returncode}); cutover is blocked. "
            "Resolve failures and rerun the suite before retrying."
        )


def save_state(data: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    data["updated_utc"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    temp = STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n")
    temp.replace(STATE)


def check_public(out: dict[str, str]) -> None:
    if listener_target() != out["GreenTargetGroupArn"]:
        raise CutoverError("PROD listener is not routed to green after the switch.")
    wait_healthy(out["GreenTargetGroupArn"], out["GreenInstanceId"])
    for url in ("https://roadmappartners.net/roadmap/login.html", "https://green-candidate.roadmappartners.net/roadmap/login.html"):
        last_code = "no response"
        for attempt in range(60):
            result = subprocess.run(
                ["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "20", url],
                text=True, capture_output=True, check=False)
            last_code = result.stdout.strip() or result.stderr.strip() or f"curl exit {result.returncode}"
            if result.returncode == 0 and last_code == "200":
                break
            if attempt < 59:
                time.sleep(5)
        else:
            raise CutoverError(f"Post-switch smoke URL did not reach HTTP 200 (last result {last_code}): {url}")


def cutover() -> None:
    out, blue, green, blue_group = preflight()
    run_candidate_acceptance()
    if not sys.stdin.isatty() or input("Type CUTOVER-PROD to pause PROD writes, sync DB, and move the listener: ") != "CUTOVER-PROD":
        raise CutoverError("Cutover confirmation was not provided.")
    state = {"phase": "write-pause", "blue_instance": blue, "blue_target_group": blue_group,
             "green_instance": green, "green_target_group": out["GreenTargetGroupArn"],
             "listener": LISTENER, "started_utc": dt.datetime.now(dt.timezone.utc).isoformat()}
    save_state(state)
    switched = False
    try:
        sync_database(blue, green, "blue-to-green-final")
        state["phase"] = "final-sync-complete"
        save_state(state)
        ssm(green, "Start green after final DB restore", "systemctl start tomcat")
        wait_healthy(out["GreenTargetGroupArn"], green)
        aws("elbv2", "modify-listener", "--listener-arn", LISTENER, "--default-actions",
            weighted_listener_action(out["GreenTargetGroupArn"], blue_group))
        switched = True
        state["phase"] = "listener-weighted-green-100-blue-0"
        save_state(state)
        ssm(green, "Enable PROD outbound services after listener switch",
            "sed -i -E 's/^SUPPRESS_EMAIL_SEND=.*/SUPPRESS_EMAIL_SEND=false/; s/^SUPPRESS_SMS_SEND=.*/SUPPRESS_SMS_SEND=false/; s/^SUPPRESS_SNS_SEND=.*/SUPPRESS_SNS_SEND=false/' /etc/default/roadmap-spring-upgrade && systemctl restart tomcat")
        check_public(out)
        aws("elbv2", "modify-listener", "--listener-arn", LISTENER,
            "--default-actions", f"Type=forward,TargetGroupArn={out['GreenTargetGroupArn']}")
        set_role_tags(green, blue)
        state["phase"] = "cutover-verified-blue-retained"
        save_state(state)
        print("Cutover checks passed. Blue Tomcat remains stopped as the rollback source; its EC2 and database are retained.")
    except Exception:
        if switched:
            print("Post-switch step failed; reconciling green DB back to blue before listener rollback.", file=sys.stderr)
            rollback(reconfirm=False)
        else:
            try:
                ssm(blue, "Resume PROD blue after pre-switch failure", "systemctl start tomcat")
            except Exception as resume_error:
                print(f"URGENT: could not restart blue Tomcat: {resume_error}", file=sys.stderr)
        raise


def rehearse_database_sync() -> None:
    out, _blue, green, blue_group = preflight()
    if listener_target() != blue_group:
        raise CutoverError("DB sync rehearsal requires the PROD default listener to remain on blue.")
    if not sys.stdin.isatty() or input("Type REHEARSE-GREEN-DB-SYNC to restore green's DB copy onto itself: ") != "REHEARSE-GREEN-DB-SYNC":
        raise CutoverError("Green DB self-sync rehearsal was not confirmed.")
    try:
        sync_database(green, green, "green-self-rehearsal")
    finally:
        ssm(green, "Start PROD green after isolated DB self-sync rehearsal", "systemctl start tomcat")
    wait_healthy(out["GreenTargetGroupArn"], green)
    code = subprocess.check_output(
        ["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "20",
         "https://green-candidate.roadmappartners.net/roadmap/login.html"], text=True)
    if code != "200":
        raise CutoverError(f"Candidate login returned HTTP {code} after DB sync rehearsal.")
    if listener_target() != blue_group:
        raise CutoverError("Unexpected PROD listener change during green DB sync rehearsal.")
    print("Green DB self-sync rehearsal passed; green is healthy and PROD listener remains on blue.")


def rollback(reconfirm: bool = True) -> None:
    account_check()
    out = outputs()
    green = out["GreenInstanceId"]
    blue = running_instance(BLUE_TAG)
    blue_group = aws("elbv2", "describe-target-groups", "--names", "roadmap-prod-origin",
                     "--query", "TargetGroups[0].TargetGroupArn", "--output", "text")
    if listener_target() != out["GreenTargetGroupArn"]:
        raise CutoverError("Rollback is only valid after the PROD listener has switched to green.")
    if reconfirm and (not sys.stdin.isatty() or input("Type RECONCILE-AND-ROLLBACK to pause green writes, sync DB to blue, and restore blue traffic: ") != "RECONCILE-AND-ROLLBACK"):
        raise CutoverError("Rollback confirmation was not provided.")
    try:
        sync_database(green, blue, "green-to-blue-rollback")
        ssm(blue, "Start blue after reverse DB reconciliation", "systemctl start tomcat")
        aws("elbv2", "modify-listener", "--listener-arn", LISTENER,
            "--default-actions", weighted_listener_action(out["GreenTargetGroupArn"], blue_group))
        wait_healthy(blue_group, blue)
        aws("elbv2", "modify-listener", "--listener-arn", LISTENER,
            "--default-actions", f"Type=forward,TargetGroupArn={blue_group}")
        if listener_target() != blue_group:
            raise CutoverError("Listener did not return to blue after database reconciliation.")
        set_role_tags(blue, green)
    except Exception:
        # Until the listener is confirmed on blue, leave PROD served by green.
        # A failed restore/start/switch must not strand the active target stopped.
        try:
            ssm(green, "Resume active green after rollback failure", "systemctl start tomcat")
        except Exception as resume_error:
            print(f"URGENT: rollback failed and active green could not be restarted: {resume_error}", file=sys.stderr)
        raise
    save_state({"phase": "rolled-back-to-blue-with-db-reconciled", "blue_instance": blue,
                "green_instance": green, "listener": LISTENER})
    ssm(green, "Restore test-safe outbound suppression after PROD rollback",
        "sed -i -E 's/^SUPPRESS_EMAIL_SEND=.*/SUPPRESS_EMAIL_SEND=true/; s/^SUPPRESS_SMS_SEND=.*/SUPPRESS_SMS_SEND=true/; s/^SUPPRESS_SNS_SEND=.*/SUPPRESS_SNS_SEND=true/' /etc/default/roadmap-spring-upgrade && systemctl restart tomcat")
    print("Rollback complete; PROD DB writes from green were copied back to blue before traffic moved.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "rehearse-db-sync", "cutover", "rollback", "sync-tags"))
    args = parser.parse_args()
    try:
        if args.command == "preflight":
            out, blue, green, blue_group = preflight()
            print(json.dumps({"account": ACCOUNT, "blue": blue, "blue_target_group": blue_group,
                              "green": green, "green_target_group": out["GreenTargetGroupArn"],
                              "listener_default": listener_target(), "production_integrations": True,
                              "listener_changes": False}, indent=2))
        elif args.command == "rehearse-db-sync":
            rehearse_database_sync()
        elif args.command == "cutover":
            cutover()
        elif args.command == "rollback":
            rollback()
        else:
            active, standby = reconcile_role_tags()
            print(json.dumps({"active_instance": active, "standby_instance": standby,
                              "role_tag": ROLE_TAG, "listener_changes": False}, indent=2))
        return 0
    except (CutoverError, subprocess.CalledProcessError, OSError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
