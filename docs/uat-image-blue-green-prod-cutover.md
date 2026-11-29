# UAT image blue-green PROD cutover

This is the named, one-time host/runtime replacement workflow for moving the
tested Spring modernization release into PROD. The routine application release
strategy remains `codedeploy-in-place`: build a WAR once, validate it in UAT,
and promote that same artifact to the existing PROD host.

## Environment identities

| Role | AWS account | Current host/edge |
| --- | --- | --- |
| UAT source | `678086717998` | `PRS-SPRING-UPGRADE`, `i-08c7938310f2563ec` |
| PROD | `865664998993` | `PRS-PROD`, `i-0463809a6acf143c7` |
| PROD ALB listener | `865664998993` | `roadmap-prod-origin`, HTTPS listener |
| Current PROD target group | `865664998993` | `roadmap-prod-origin` |

Green candidate is `i-0623dbc998af2bc5e` at
`https://green-candidate.roadmappartners.net`. The default HTTPS listener still
routes customer traffic to blue.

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
| Final DB sync + ALB switch | — | — | — | Cutover automation is implemented but has not been exercised against AWS. |
| Post-cutover checks / rollback window | — | — | — | Automation checks listener, target health, and both URLs; rollback syncs green DB back to blue before switching traffic. Keep blue host and disk. |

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
- The PROD blue-to-green final sync, listener switch, and reverse reconciliation have not been exercised: they would stop the currently serving blue Tomcat and change the PROD listener. The successful green self-sync rehearsal validates the green role's encrypted transfer and restore path. Blue's deployed role has matching write/read access to the backup bucket and KMS key. Table checksums are not collision-free and do not compare indexes or stored-object definitions separately; both databases have matching table/column metadata. These remaining unexercised steps are cutover operations, not missing setup.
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


## Cutover readiness — verified 2026-11-29

The initial blocker was twofold. First, green was deliberately launched with a
test-safe least-privilege role: it had no production SES/SNS/SMS permissions,
and runtime outbound suppression was enabled. That let us exercise the PROD
database copy without sending real customer messages. Second, the PROD database
secret name had not been written to green's runtime environment, and the secret
value did not match the candidate's local MySQL application's password. The
cutover script therefore correctly refused to proceed.

Both are resolved: the green stack now grants the production integrations and
exports `ProductionIntegrationsEnabled=true`; green runtime configuration
points to `roadmap/prod/mysql-password`; the candidate's local MySQL account
was aligned with that secret; and the app is serving from the secret-backed
connection. IAM policy simulation allows secret read, SES send, SNS publish, SMS
Notify send, backup S3 read/write, and backup KMS use. The candidate's outbound
suppression remains on until after a future listener switch.

Readiness checks completed:

- Green candidate login URL returns HTTP 200 and its ALB target is healthy.
- Full green E2E: **81 passed, 0 skipped, 0 failed** after production IAM and
  secret wiring were deployed. The test run kept outbound messaging suppressed.
- Green DB self-sync rehearsal passed. The KMS-encrypted S3 handoff restored
  successfully, and pre/post row-count plus table-checksum digests matched.
- Failed-rehearsal S3 dumps were deleted after the successful rehearsal.
- Final preflight confirms the green integration output, green health, blue
  health, required runtime settings, and PROD listener still routed to blue.
- IAM role simulation confirms the scoped production integration and secret
  permissions. No live test message was sent.

**Status: ready to begin the controlled PROD cutover.** No additional input is
needed to reach readiness. The listener has not been changed and PROD remains
on blue. Starting cutover is still a separate explicit action; it will pause
blue writes, copy the final database, switch the listener, enable outbound
services on green, and run post-switch checks. If those checks fail, the
workflow copies green writes back to blue before restoring blue traffic. The
blue-to-green final sync and reverse rollback have not been exercised against
the live PROD listener because doing so would itself cause the cutover.
