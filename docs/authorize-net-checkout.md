# Authorize.Net checkout and browser policy

This note records the live checkout configuration and the CSP requirements for
the hosted payment page. It complements the credential migration task; it does
not replace or rotate provider credentials.

## Environment configuration

The application selects the Authorize.Net API endpoint from
`AUTHORIZE_NET_ENVIRONMENT`. The Java property defaults to `SANDBOX` as a
fail-safe, so the runtime environment must set the value explicitly:

| Environment | Runtime value | Credential status |
| --- | --- | --- |
| UAT | `SANDBOX` | The new UAT sub-account (678086717998) does not currently contain `roadmap/uat/authorize-net`; UAT payment credentials/token issuance are not verified. |
| PROD | `PRODUCTION` | Uses `roadmap/prod/authorize-net` in Secrets Manager. |

The PROD host's `/etc/default/roadmap-spring-upgrade` is configured by
`scripts/configure_prod_green_runtime.py`; `make spring-prod-enable-authorize-net`
applies the `prod-active` configuration to the tagged active host and restarts
Tomcat. The UAT Ansible playbook writes `AUTHORIZE_NET_ENVIRONMENT=SANDBOX`.
Credentials remain in Secrets Manager and are not configuration-file values.
Do not treat the UAT mode setting as proof that UAT checkout works; the UAT
secret and instance-role access still need to be provisioned before sandbox
token issuance can be tested there.

`make check-auth-net` is a read-only production API check using
`GetMerchantDetails`. It verifies authentication and reports whether the
merchant is in test mode. It does not create a payment.

## Hosted payment request and CSP

`Register Now` requests an Accept Hosted token from the Roadmap application,
then POSTs that token to Authorize.Net's hosted payment page. That POST opens the
payment page; it does not charge a card. A charge can occur only after the
customer enters payment details and submits the gateway form.

Accept Hosted return and cancel links use the single JSON
`hostedPaymentReturnOptions` setting in `AuthorizeNetService` in the
`roadmap-website` repository. The browser must also be permitted to POST to the
two exact gateway hosts. The shared policy in
`lib/roadmap-security-headers.ts` sets:

```text
form-action 'self' https://secure.authorize.net https://test.authorize.net
```

The policy is used by the PROD CloudFront stack and Spring UAT edge stack. The
legacy UAT CloudFront stack also imports the shared policy. The Apache origin
policy in `roadmap-website/scripts/ops/apply-edge-headers.sh` mirrors the same
allowlist. Keep these sources in sync; do not broaden the rule to all hosts.

## Regression check

`roadmap-website/e2e/payment-initiation-prod.test.ts` exercises the real PROD
pricing page and token endpoint, observes the browser POST to the hosted-page
URL, and fails on a form-action CSP console error. Playwright intercepts and
aborts the gateway POST, so it verifies that the browser can initiate the
hosted-page navigation without submitting card data or creating a transaction.
Run it with:

```sh
make test-prod-payment-initiation
```

The test checks the hosted-page navigation and CSP only; a completed live
transaction has not been tested by this check.

## Deployment record — 2026-12-02

- PROD runtime mode was set explicitly to `PRODUCTION`; the read-only merchant
  check returned `test mode: false`.
- The PROD app returned an Accept Hosted token, and the browser-level test
  passed after the CSP update.
- The shared CloudFront policy was deployed to `RoadmapProdCloudFrontStack`
  and `RoadmapSpringUatEdgeStack`. Both public pricing pages returned the
  allowlist above. These policy updates did not restart the app.
- No card data was submitted and no payment was charged during validation.

The live API credential/key rotation remains tracked separately in task-agent;
this configuration record does not claim provider-key rotation is complete.
