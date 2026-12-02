# DNSSEC, GuardDuty, and audit archive verification — 2026-12-02

## DNSSEC signing

- Route 53 signing is enabled for `roadmappartners.net` and `retirementtaxanalyzer.com`.
- Each hosted zone has an ACTIVE KSK using the shared customer-managed ECC P-256 KMS key in `us-east-1`.
- Both domains return DNSKEY and RRSIG records, and A-record lookups still resolve through Cloudflare.
- The largest explicit Route 53 record TTL is 172,800 seconds (48 hours) in both zones.
- No registrar DS records have been published. The trust-chain step must wait at least 48 hours after signing became effective at 2026-12-02 19:11:30 UTC; use 2026-12-04 19:12 UTC as the earliest safe DS publication time. Then add the exact DS record for each domain at its registrar and verify with public DNSSEC validators.
- `roadmappartners.net` is registered at GoDaddy; `retirementtaxanalyzer.com` is registered with Amazon Registrar.

KSK DS values returned by Route 53:

| Domain | Key tag | Algorithm | Digest type | Digest |
| --- | ---: | ---: | ---: | --- |
| `roadmappartners.net` | 30519 | 13 | 2 | `549A973E351DFED5060CB1B4D1EAA376F0B7A38BF3FF2E7B1A6E7758A3FF61DB` |
| `retirementtaxanalyzer.com` | 30519 | 13 | 2 | `78DF5D347B33925F1F9C02F580370D207AAE055982CA6178C4F38EBFD38BAE56` |

## GuardDuty alert route

- GuardDuty findings from `us-west-1` match an EventBridge rule on the central `RoadmapGuardDutyFindings` bus.
- Findings from `us-east-1` match an enabled rule that forwards to that bus using a dedicated `events:PutEvents` role.
- The central rule targets the existing `site-alarm-topic` in `us-west-1`.
- The SNS policy preserves the account owner permissions and grants `sns:Publish` only to the specific central EventBridge rule.
- The SNS email subscription for `mark@bizkite.net` is confirmed. End-to-end receipt of a generated test finding still needs confirmation; configuration alone does not prove mailbox delivery.
- A labeled sample finding (`Backdoor:EC2/DenialOfService.Tcp`) was generated in `us-east-1` on 2026-12-02. CloudWatch recorded one invocation of the east forwarding rule, one message published to the central SNS topic, and two SNS notifications delivered. The topic has exactly two confirmed subscribers: `mark@bizkite.net` and the notification bridge. The SNS delivery metric supports successful delivery to the email subscription; mailbox receipt/read remains unconfirmed.

The assessment should keep GuardDuty alert delivery in UNKNOWN until a sample finding reaches the operational owner and the receipt is recorded.

## Audit archive retrieval

The repeatable command is `AWS_PROFILE=westmonroe-support make audit-archive-check` from `roadmap-iac`.

Result from 2026-12-02 19:08:35 UTC:

- Trail: `management-events`; multi-region and logging enabled.
- Latest delivery: 2026-12-02 11:07:11 PST; no delivery error.
- Bucket: `aws-cloudtrail-logs-865664998993-a78b323b`; S3 server-side encryption is AES-256.
- Retrieved an object last modified 2025-11-30 23:56:04 UTC (366 days old); 6,825 bytes downloaded and size-checked without printing its contents.
- CloudTrail log-file validation was enabled on 2026-12-02. A second readback at 2026-12-02 19:26:46 UTC confirmed the trail still logs without delivery errors, reports log-file validation enabled, and can retrieve the 366-day-old object. Verify that new digest files arrive and validate after the next delivery cycle.

The bucket is off-host and has retained retrievable logs beyond one year. This check did not establish cross-account immutability; the bucket currently has no versioning or Object Lock.
