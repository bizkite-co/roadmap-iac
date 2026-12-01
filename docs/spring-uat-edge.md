# Spring modernization UAT edge

## Current deployment

The Spring modernization host is reachable at `https://uat.roadmappartners.net`.
The application URL `https://uat.roadmappartners.net/roadmap/login.html` returned
HTTP 200 with a valid TLS certificate on 2026-11-28. The target group was
healthy when the edge stack was deployed. The full Playwright suite is being
run against this endpoint; its results are recorded in the Spring-upgrade task.

| Component | Account / region | Resource |
| --- | --- | --- |
| UAT app EC2 (`PRS-SPRING-UPGRADE`) | 678086717998 / us-west-1 | `i-08c7938310f2563ec` (`m7i.large`) |
| UAT ALB | 678086717998 / us-west-1 | `Roadma-Sprin-c1tsWpRCiZCg-1367260952.us-west-1.elb.amazonaws.com` |
| CloudFront distribution | 678086717998 | `E24Q4E2279W1BF` (`d1e3rtyz801wlr.cloudfront.net`) |
| Route 53 hosted zone | 865664998993 | Shared `roadmappartners.net` zone |

The UAT account owns the app host, ALB, CloudFront distribution, and certificates.
The shared Route 53 hosted zone remains in account 865664998993. Its
`uat.roadmappartners.net` alias now points to the new distribution, and
`uat-origin.roadmappartners.net` resolves to the new ALB. The CloudFront viewer
certificate is the exact `uat.roadmappartners.net` certificate in us-east-1;
the ALB origin certificate is in us-west-1. ALB ingress accepts HTTPS from the
CloudFront origin-facing prefix list, and the host accepts Apache HTTP only from
the ALB security group.

## Deployment and recovery

Deploy or synthesize the edge stack from `roadmap-iac` with the UAT account
environment loaded:

```sh
make spring-uat-edge-synth
make spring-uat-edge-deploy
```

The deploy wrapper uses CloudFormation directly so this account does not need a
CDK bootstrap stack. `SPRING_UAT_EDGE_ALIAS_MODE` supports `none`, `wildcard`,
and `uat`. The current stack owns `uat.roadmappartners.net`, so routine deploys
must keep the default `uat` mode. Use `none` only when intentionally removing
the alias; use `wildcard` only for a planned cross-account alias transfer.

Use `make status-uat`, `make stop-uat`, and `make start-uat` in
`roadmap-website` to manage the dedicated Spring host. The measured stop-to-app
ready restart was 39 seconds. The legacy management-account `PRS-UAT` EC2 was
stopped after the public hostname was verified against the new host on
2026-11-28; restarting that instance is possible if rollback is needed, but the
DNS alias would also need to be moved back.

## Deployment history

The first ALB/CloudFront deployment failed because using the CloudFront managed
prefix list on two ALB ports exceeded the security-group rule quota. The unused
HTTP origin listener was removed; CloudFront handles viewer HTTP-to-HTTPS
redirects, and the HTTPS-only origin deployment completed successfully.

The CloudFront custom alias was moved from the management account to the UAT
account with CloudFront's cross-account alias transfer process. A temporary
wildcard alias/certificate was used to establish ownership, then removed after
the exact UAT alias and certificate were active. The temporary DNS proof TXT
record was deleted after transfer. A wildcard ACM validation CNAME and the
wildcard certificate remain, unused; ACM certificates have no hourly charge.

## Operating system and hostname root

The current host is Ubuntu 24.04. The CDK image parameter selects Canonical's
Ubuntu image, and the Ansible playbook asserts Ubuntu 24.04 and uses its apt,
Apache, service, and package paths. The application is Java/Tomcat, but Debian
portability has not yet been tested; the current host build should not be
described as cross-distro IaC.

Apache's packaged default page was visible at the hostname root after cutover.
The Ansible managed vhost now redirects `/` to
`https://uat.roadmappartners.net/roadmap/login.html`. The `/roadmap` context is
retained while the application modernization and route checks continue.

## Source files

- `bin/spring-uat-edge.ts`
- `lib/spring-uat-edge-stack.ts`
- `scripts/deploy-spring-uat-edge.sh`
- `spring-uat-edge.config.json`
- `Makefile` targets `spring-uat-edge-build`, `spring-uat-edge-synth`, and
  `spring-uat-edge-deploy`
