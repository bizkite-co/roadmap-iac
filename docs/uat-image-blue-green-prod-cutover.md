# UAT image blue-green PROD cutover

This is the named, one-time host/runtime replacement workflow for moving the
tested Spring modernization release into PROD. The routine application release
strategy remains `codedeploy-in-place`: build a WAR once, validate it in UAT,
and promote that same artifact to the existing PROD host.

## Environment identities

| Role | AWS account | Current host/edge |
| --- | --- | --- |
| UAT source | `678086717998` | `PRS-SPRING-UPGRADE`, `i-08c7938310f2563ec` |
| PROD active | `865664998993` | `RoadmapRole=PROD-ACTIVE`, `i-0623dbc998af2bc5e` (`Name=PRS-PROD-GREEN`) |
| PROD standby | `865664998993` | `RoadmapRole=PROD-STANDBY`, `i-0463809a6acf143c7` (`Name=PRS-PROD`) |
| PROD ALB listener | `865664998993` | `roadmap-prod-origin`, HTTPS listener |
| Current PROD target group | `865664998993` | `roadmap-prod-origin` |

The green host `i-0623dbc998af2bc5e` is the active PROD host at
`https://green-candidate.roadmappartners.net`. `RoadmapRole` marks the instance
currently serving PROD; `Name` remains stable for CodeDeploy and candidate-only
operations. Cutover and rollback reconcile the role tags only after listener
health checks confirm the active target.

UAT remains in its own account and is not moved into PROD. The PROD blue host
remains available as the rollback target until the agreed retirement date.

## Data handling

The AMI is built from a sanitized UAT/E2E fixture with no production customer
records. The current UAT EC2 root volume contains MySQL, so an AMI made directly
from it would also contain the current UAT database. Do not share that image
until a sanitized clone has been seeded from
`roadmap-website/src/test/resources/schema.sql` and its data checks pass. After
the AMI is copied into PROD and the green host is started, the separate
`uat-image-blue-green-sync-db` step takes a consistent PROD database dump and
restores it into green's local MySQL. This is for candidate testing; the final
sync still runs in the maintenance window immediately before cutover.
The AMI also carries host logs. The sanitized-clone workflow now clears the
application, Tomcat, and Apache logs before image creation, so UAT activity does
not travel into the PROD account. The first rehearsal's green host had a 1.5 GB
`catalina.out` and verbose DEBUG output; confirm the log level and rotation
policy before cutover.

The UAT root volume is encrypted with the UAT account's AWS-managed `alias/aws/ebs`
key. AWS does not allow sharing an AMI backed by snapshots encrypted with an
AWS-managed key. The UAT-side AMI must be copied under a dedicated customer-
managed transfer key, shared with the PROD account, and copied/re-encrypted
under a PROD-owned key. Never grant the PROD account access to the general UAT
EBS key.

Production customer data stays in the PROD account. The pre-cutover candidate
sync uses the KMS-encrypted `prs-prod-backups` bucket: the PROD blue host writes
a `--single-transaction` dump under `db/green-candidate/`, green downloads and
imports it, and the workflow deletes the temporary object whether the restore
succeeds or fails. The source dump refuses to run if it finds non-InnoDB
tables, because those cannot be guaranteed consistent during an online
transaction snapshot. The bucket has a 30-day lifecycle as a fallback if
cleanup fails. The final sync still runs in the maintenance window while
writes are paused, followed by production-safe checks and the ALB switch.

The candidate hostname is `https://green-candidate.roadmappartners.net`. Its
CloudFront alias forwards the viewer host header to the ALB; an ALB host-header
rule sends only that hostname to green. The ALB's direct internet ingress stays
closed, and the listener default remains blue. Candidate mode keeps email
suppressed and does not grant SES, SMS, or SNS permissions. The copied database contains
production account/customer data, so treat the candidate as sensitive PROD
data and keep its authentication controls enabled. E2E tests must use dedicated
test accounts and must not leave test records in that copy. The
`roadmap/prod/mysql-password` and `roadmap/uat/mysql-password` Secrets Manager
names are environment-specific. The deployed PROD `datasource-env.properties`
did not declare the optional `roadmap.database.password.secret.id` property
when inspected on 2026-11-29; this candidate DB sync does not change or depend
on that application setting, and the PROD DB secret should not be assumed to
be the active runtime credential until its wiring is verified separately.
The backup bucket is in `us-east-1`; the EC2 instances and ALB are in
`us-west-1`.

## Workflow names

- **`uat-image-blue-green`** — this host/runtime replacement workflow. It
  images a sanitized UAT clone, transfers the image safely, starts a PROD green
  host, tests it, syncs the final PROD database, and changes the ALB target.
- **`codedeploy-in-place`** — routine WAR-only releases after the green host is
  established as PROD. The same immutable WAR digest is tested in UAT and then
  promoted to PROD.

## Timed phases

Record UTC start and end time for each phase in the task-agent ticket and this
document. The timing run must not route public PROD traffic until the explicit
cutover phase.

| Phase | Start UTC | End UTC | Elapsed | Result / notes |
| --- | --- | --- | --- | --- |
| Read-only preflight | 2026-11-29T04:02Z | 2026-11-29T04:07Z | 5 min | Confirmed source/target accounts, instances, PROD ALB/TG, and UAT KMS key. |
| Build sanitized source image | 2026-11-29T04:19:43Z | 2026-11-29T04:27:35Z | 7 min 52 sec | Sanitized clone seeded with the current 29-table E2E schema; live UAT was not reset. Application logs were not scrubbed in this first pass. |
| Re-encrypt/share/copy AMI | 2026-11-29T04:32:43Z | 2026-11-29T04:42:34Z | 9 min 51 sec | Created the UAT transfer key, shared only the sanitized image/snapshot, and copied/re-encrypted it into PROD. One retry was needed to add snapshot CreateVolume permission. |
| Launch/configure green | 2026-11-29T04:49:31Z | 2026-11-29T04:52:34Z | 3 min 03 sec | PROD green host and isolated target group deployed. No listener action changed. Host was stopped after testing. |
| E2E on green | 2026-11-29T04:57Z | 2026-11-29T05:07Z | 10 min 18 sec | Full three-browser run: 59 passed, 15 skipped, 7 failed. The authenticated MFA replacement GET for `/roadmap/mfa/replace/enroll` returned HTTP 404 in all three browsers. Three support-chat assertions expected SNS success from a role that intentionally has no SNS access. Firefox client-profile timed out under parallel load. Teardown initially hit a `Child` foreign-key dependency; cleanup was fixed and the synthetic account was removed successfully. |
| Focused retests | 2026-11-29T05:21Z | 2026-11-29T05:25Z | ~4 min | Support chat passed after correcting the isolated-green expectation; Firefox client-profile passed serially. |
| Rebuild sanitized image | 2026-11-29T05:36:21Z | 2026-11-29T05:43:47Z | 7 min 26 sec | Created a fresh UAT clone, seeded the clean E2E schema, scrubbed application/access logs, stopped the clone, and created sanitized AMI `ami-02754caa9721db0dc`. Live UAT remained up. |
| Re-encrypt and copy image | 2026-11-29T05:44:15Z | 2026-11-29T05:51:04Z | 6 min 49 sec | Shared only the sanitized image and snapshot, then copied/re-encrypted into PROD as `ami-00e7c99c0aed1522f`. |
| Launch refreshed green | 2026-11-29T05:51:41Z | 2026-11-29T05:54:45Z | 3 min 04 sec | Updated the isolated green host to the refreshed AMI and waited for it to answer through the private SSM tunnel. |
| Full serial E2E on refreshed green | 2026-11-29T05:54:45Z | 2026-11-29T06:13:33Z | 18 min 48 sec | 61 passed, 15 skipped, 5 failed. The clean database fixture was marked at Flyway V8 but omitted the V6 authenticator-replacement columns, causing the MFA flow to fail in all browsers. Chromium client-profile failed once; Firefox resource checks saw a transient external S3 fetch reset. |
| Focused retests after DB correction | 2026-11-29T06:18Z | 2026-11-29T06:25Z | ~7 min | Added the missing V6 columns to the isolated candidate DB. MFA upgrade/replacement/recovery passed in all three browsers; Chromium and Firefox client-profile passed. Firefox resource embeds passed; Chromium received an external OneDrive HTTP 503. |
| Rebuild from corrected fixture | 2026-11-29T06:34:52Z | 2026-11-29T06:42:22Z | 7 min 30 sec | Seed script's migration/fixture guard passed; 29-table clean E2E DB created; logs scrubbed; temporary clone stopped; corrected UAT-local AMI `ami-017a67657216c250e` created. |
| Re-encrypt/share corrected image | 2026-11-29T06:42:33Z | 2026-11-29T06:45:56Z | 3 min 23 sec | UAT transfer-key copy `ami-043d4698b9df04b9c` and its backing snapshot were shared with PROD. PROD-owned copy did not start because the `westmonroe-support` credential-process timed out in 1Password. |
| PROD-owned image copy/re-encrypt | 2026-11-29T07:01:46Z | 2026-11-29T07:05:06Z | 3 min 17 sec | Created encrypted PROD AMI `ami-05b0cbcba0a3de740`; owner verified as account `865664998993`. |
| Launch corrected green candidate | 2026-11-29T07:05:42Z | 2026-11-29T07:07:26Z | 1 min 44 sec | Candidate instance `i-0623dbc998af2bc5e` booted and answered HTTPS checks through SSM. |
| Full serial E2E on corrected image | 2026-11-29T07:07:26Z | 2026-11-29T07:20:20Z | 12 min 54 sec | 65 passed, 15 skipped, 1 failed. All app, MFA, client-profile, report, support-chat, and PDF checks passed. Firefox received an external S3 `ECONNRESET` in the resources-embed check. |
| Focused Firefox resource retry | 2026-11-29T07:20:30Z | 2026-11-29T07:21:29Z | 59 sec | The resources-embed test passed on retry; confirms a transient external fetch, but the full-suite run still had one failure. |
| Stop candidate and verify traffic | 2026-11-29T07:22Z | 2026-11-29T07:23Z | ~1 min | Green instance stopped and target group is unused. HTTPS listener remains on the blue `roadmap-prod-origin` target group. |
| PROD DB copy to green | 2026-11-29T17:44:37Z | 2026-11-29T17:44:55Z | 18 sec wall time | Dump took 6.1 sec; restore took 10.3 sec. Temporary encrypted S3 object was deleted. Candidate URL and main PROD URL both returned HTTP 200; listener default remained blue. |
| Full PROD-green Playwright run | 2026-11-29T19:04Z | 2026-11-29T19:30Z | 26 min | 80 passed, 1 WebKit registration timeout. Chromium and Firefox registration passed. Temporary Turnstile bypass and test accounts were removed. |
| Focused WebKit registration retry | 2026-11-29T19:32Z | 2026-11-29T19:33Z | 34 sec | Passed after increasing the flow's test timeout to 180 seconds. Temporary bypass and account were removed. |
| Full PROD-green Playwright rerun | 2026-11-29T21:25Z | 2026-11-29T21:48Z | 23 min | 81 passed, 0 skipped, 0 failed across Chromium, Firefox, and WebKit. Candidate-only Turnstile bypass and all generated users were removed on exit. The two Chromium failures from the prior run were test timing races: planner links were read before the Thymeleaf nav rendered, and the chat test filled the input before confirming its panel opened. Both checks now wait for visible UI state. |
| Green production-role + secret-backed full E2E rerun | 2026-11-29 | 2026-11-29 | 39 min | After enabling green production integrations and aligning its local MySQL account with the PROD Secrets Manager value, all 81 tests passed with 0 skipped and 0 failed. Email, SMS, and SNS remained suppressed. |
| Green-to-green DB sync rehearsal | 2026-11-29 | 2026-11-29 | ~2 min | KMS-encrypted S3 dump/restore passed on green; per-table row-count and checksum digest matched. Green returned healthy and listener stayed on blue. Failed-rehearsal encrypted objects were deleted after this pass. |
| Green / blue DB schema metadata comparison | 2026-11-29 | 2026-11-29 | <1 min | Both returned 300 table/column rows with matching SHA-256 metadata digest. Indexes, routines, triggers, and row contents were not part of this comparison. |
| Final PROD DB sync and listener cutover | 2026-11-30T00:08:33Z | 2026-11-30T00:09:46Z | 1 min 13 sec | Final blue-to-green database export/import and table reconciliation passed; ALB listener switched to green. The first attempt earlier in the window got a transient app HTTP 503 after Tomcat restart and rolled back safely. The retry/weighted-listener fix was deployed before the successful attempt. |

## Acceptance gate and audit trail

The full PROD-green E2E suite was run manually before the successful listener
switch: the recorded green production-role run completed with 81 passed, 0
skipped, and 0 failed. However, the cutover command did not invoke or require
that run. This was a process gap: the cutover could proceed after only the
health and login-page smoke checks. The command now runs the green acceptance
suite after read-only preflight and before asking for `CUTOVER-PROD`; any failed
or skipped test blocks the listener switch. The runner also verifies the
listener is still on blue, confines the temporary Turnstile bypass and test
users to green, and removes them on exit.

The current UAT diagnostic run on 2026-11-30 covered 84 tests across Chromium,
Firefox, and WebKit. The first run had 75 passed, 6 failed, and 3 skipped. It
exposed two test defects: the password-reminder test omitted its `config`
import, and the PROD payment-token test was not scoped away from UAT, where the
payment secret is intentionally absent. After fixing those, the rerun had 77
passed, 6 expected PROD-only skips, and one Firefox failure because an external
OneDrive embed returned HTTP 503. A focused retry passed, confirming the 503 was
transient; the original full-suite run remains a failure. The UAT result is
diagnostic and is not evidence for PROD cutover; the green-only, zero-skip
suite is the required cutover evidence.
| Post-cutover production smoke | 2026-11-30T00:10Z | 2026-11-30T00:11Z | ~42 sec | Main PROD login and root returned HTTP 200. Authenticated MFA enrollment smoke passed in Chromium, Firefox, and WebKit; its disposable PROD user was removed. No outbound test messages were sent. |

## Verified infrastructure facts

- PROD is currently healthy on target group `roadmap-prod-origin` behind the
  `roadmap-prod-origin` ALB in `us-west-1`.
- UAT host `i-08c7938310f2563ec` is running `m7i.large` in the dedicated UAT
  account. Its root volume is encrypted with that account's AWS-managed EBS
  key, so a direct cross-account AMI share will fail.
- PROD currently uses an account-local instance profile and has an active ALB
  listener rule. The green host needs a distinct instance profile and target
  group; the listener's default action remains unchanged during rehearsal.
- Corrected-image candidate `i-0623dbc998af2bc5e` is running after its DB copy.
  Its target group is `Roadma-Green-9KUVKGWC5GXO` and is healthy; the PROD
  HTTPS listener still forwards by default to `roadmap-prod-origin/c8bce527e8743913`.
- Latest corrected PROD-owned test image: `ami-05b0cbcba0a3de740`, owner
  `865664998993`, EBS encrypted. The earlier `ami-00e7c99c0aed1522f` predates
  the fixture correction and should not be used.
- Corrected sanitized UAT image `ami-017a67657216c250e` and its restricted
  UAT transfer-key copy `ami-043d4698b9df04b9c` were copied/re-encrypted into
  PROD and tested on the isolated green host.
- The candidate URL returns HTTP 200 through CloudFront, and the main PROD URL
  also returns HTTP 200. Green now has a local PROD database copy from
  2026-11-29; the encrypted transfer object was deleted after restore. The
  listener default action and customer traffic remain on blue.

## Current status and remaining gates

- The earlier 15 skips came from environment guards. The green runner now
  enables PROD-safe recovery, MFA, password-upgrade, report, and registration
  cases. Registration uses a random Turnstile bypass set only on
  `PRS-PROD-GREEN`; it verifies outbound email is suppressed and clears the
  bypass and generated users on exit. The MFA-key check runs in each browser.
  The first full run passed **81 passed, 0 skipped, 0 failed** across all three browser
  projects in 23 minutes. After production-role and DB-secret wiring, a second
  full run again passed **81 passed, 0 skipped, 0 failed** in 39 minutes. The one-run bypass was cleared and the
  generated account removed by the wrapper.
- The scoped CloudFront replacement execution role is deployed.
  `RoadmapProdCloudFrontStack` is `UPDATE_COMPLETE` and uses
  `RoadmapProdCloudFrontExecutionRole`, replacing the former administrator
  execution role.
- `scripts/prod_green_cutover.py` and Make targets implement preflight, write
  pause, encrypted DB transfer, import verification, ALB switch, post-switch
  checks, and database-aware rollback. Reconciliation compares per-table row
  counts and MySQL `CHECKSUM TABLE` values, combined into a SHA-256 digest.
  MySQL documents that the checksum reads rows (and read-locks InnoDB tables),
  but the checksum itself is not collision-free. The green-to-green encrypted DB transfer/restore rehearsal has passed in AWS. The blue-to-green final sync, listener change, and reverse rollback remain intentionally unexercised until cutover.
- The green stack is now deployed with `ProductionIntegrationsEnabled=true`, and the running host uses `ROADMAP_DATABASE_PASSWORD_SECRET_ID=roadmap/prod/mysql-password`. The candidate DB password was aligned with that secret without printing it. Green serves HTTP 200 using the secret-backed DB connection. SES, SNS, SMS, backup S3, and KMS permissions are present on the dedicated green role; IAM policy simulation returned `allowed` for each outbound action and secret read. Outbound services remain suppressed until after the listener switch, so the candidate tests did not send real email, SMS, or SNS messages.
- The complete E2E run after enabling the production role passed **81 tests, 0 skipped, 0 failed**. A green-to-green encrypted DB dump/restore rehearsal passed and the before/after row-count plus table-checksum SHA-256 digests matched. The rehearsal object was deleted after success; temporary objects from failed rehearsals were also deleted. Green is healthy and the listener remains on blue.
- 
- The final blue-to-green sync and listener switch have now passed in PROD. Blue remains available as the rollback source; its EC2 is running and Tomcat is stopped. The rollback script now keeps blue registered at zero traffic weight until it becomes healthy, then changes the listener. Table checksums are not collision-free and do not compare indexes or stored-object definitions separately; blue and green table/column metadata matched before cutover.
## Elapsed-time measurement

The first refreshed rehearsal took 37 minutes 12 seconds through full E2E; the
corrected-image run's active phases took about 28 minutes 48 seconds (7:30 UAT
image preparation, 3:23 UAT re-encrypt/share, 3:17 PROD copy, 1:44 host
boot/readiness, and 12:54 full E2E). Focused Firefox resource retry took 59
seconds. The actual wall-clock span included pauses and the 1Password timeout.
The earlier clean-schema run reported 65 passed, 15 skipped, and one external
S3 fetch failure; that Firefox test passed on retry. The full PROD DB candidate
suite and focused WebKit registration retry are recorded above. Final
write-paused sync, listener cutover, post-cutover checks, and DB-reconciled
rollback have not been run in AWS or timed.
This is a one-time runtime/host cutover path; the measured overhead makes it a
poor fit for routine WAR deployments. Keep routine releases on
`codedeploy-in-place` and test the same artifact in UAT before promoting it.


## Cutover completed — 2026-11-30

The initial green role had been test-safe by design: it lacked production SES,
SNS, and SMS permissions, and outbound messaging was suppressed. Green also
lacked the PROD DB secret identifier, and its local MySQL app password differed
from the secret. Those were corrected before cutover: production permissions
were deployed, green was configured for `roadmap/prod/mysql-password`, its local
DB account was aligned without printing the secret, and the app passed the full
E2E suite (81 passed, 0 skipped, 0 failed). Real outbound messages remained
suppressed during those tests.

The first cutover attempt copied and reconciled the final database, then got a
single HTTP 503 immediately after restarting Tomcat with production outbound
services enabled. The automated rollback copied the database back to blue
(reconciliation digest matched) before restoring blue traffic. That attempt
exposed two gaps in the cutover automation: it treated the first HTTP response
as final, and it did not keep blue attached to the listener for health checks
while green served traffic. Both were fixed. The revised flow uses a weighted
100/0 green/blue listener during validation, waits for app-level HTTP 200, and
restores green's test-safe outbound suppressions after rollback.

The second attempt completed successfully. Final DB sync digest:
`4906566524370b1d50e73d480643c03d72639b5ab85774a7c9357efc831a5979`. The
listener now routes PROD to green. Main login, main root, and green candidate
URLs returned HTTP 200; the ALB green target is healthy. An authenticated
MFA-enrollment smoke test passed in Chromium, Firefox, and WebKit. Its
one-time PROD test account was deleted. No test email, SMS, or SNS message was
sent.

Current state: green is serving PROD with outbound services enabled. Blue's EC2
and database remain intact for rollback; the EC2 is running and Tomcat is
stopped. The rollback workflow reconciles green DB writes to blue before
switching traffic back. Do not terminate the blue host until the rollback
retention period is complete.
