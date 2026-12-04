# Roadmap outbound email

- Provider and transport: Amazon SES v2 API (`SendEmail` with raw MIME content).
- Region: `us-west-1`.
- From address: `support@retirementtaxanalyzer.com`.
- Application mail routing is configured in `roadmap-website/src/main/resources/mail.properties`. Test BCC delivery is disabled.
- Configuration set: `prs-default`.
- Runtime identity: the EC2 application instance role `AmazonSSMRoleForInstancesQuickSetup`, currently shared by UAT and PROD.
- Permission: `ses:SendEmail`, limited to the `support@retirementtaxanalyzer.com` sender identity and `prs-default` configuration set, with an exact `ses:FromAddress` condition.
- SMTP usernames/passwords and Secrets Manager mail secrets are not used by the application.

The `RoadmapSesOutboundMailStack` records these settings as CloudFormation outputs and manages the application role policy. The SES identity and configuration set already exist in AWS and are referenced by the stack rather than recreated.

## Password-reset send and delivery evidence

- A successful SES API response is logged with the SES message ID, recipient count, purpose tag, and Roadmap user ID. Recipient addresses, message bodies, and reset tokens are not logged.
- Password-reset messages carry the SES tags `purpose=password-reset` and `roadmap_user_id=<id>`.
- The existing `ses-email-events` SNS destination is subscribed to the CDK-managed `SesEmailEventLogger` Lambda. It writes sanitized send, delivery, bounce, complaint, reject, and delay summaries to `/roadmap/prod/ses-email-events`.
- The event log group retains these records for 90 days. The event consumer logs no recipient addresses or free-form SMTP diagnostics.
- `Send` means SES accepted the API request. `Delivery` means the recipient mail server accepted the message; it does not prove inbox placement or that a person read it.
- The reset UI reports failure if SES did not return an accepted result. Ambiguous network failures are logged with the SES request ID when available and should be checked before retrying.

Deploy with `make deploy-ses-mail` from this repository. The matching application settings are `aws.ses.region`, `aws.ses.configuration.set`, and `mail.support` in `roadmap-website/src/main/resources/mail.properties`.
