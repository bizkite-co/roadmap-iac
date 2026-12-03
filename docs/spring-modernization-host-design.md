# Spring modernization host design

Status (2026-12-03): AWS Organizations OU `UAT` (`ou-qhuj-c6th6s4k`) contains member account `Roadmap UAT` (`678086717998`). `RoadmapSpringModernizationHostStack` runs there in `us-west-1` as instance `i-0a73b388fddb13b6a`, from cleaned baseline image `ami-055a3cb596e594fee`. Ubuntu 24.04, Tomcat 11.0.29, Java 17, MySQL 8.0.46, Apache, CodeDeploy, and CloudWatch Agent are configured. UAT root, login, and pricing routes return HTTP 200. Jasper PDF filling exposed a missing fontconfig setup; Ansible installs `fontconfig` and `fonts-dejavu-core`.

The UAT Authorize.Net secret container `roadmap/uat/authorize-net` now exists in this account and region. It has no credential value yet; the UAT host role has scoped read access, and Ansible configures the application to use it in `SANDBOX` mode. Populate it only with sandbox credentials when the account administrator provides them.

The UAT database cleanup on 2026-12-03 retained all 1,068 user accounts and login history, removed 9,120 clients and their dependent financial records not owned by `appdev`, and retained the 76 `appdev` clients. The cleaned host image is the new IaC baseline. The prior pre-cleanup image `ami-0bf5746cee979024e` remains an encrypted rollback copy and still contains the removed UAT client records; review its retention after the rollback window.

On 2026-12-03, a host-stack update unexpectedly replaced the EC2 because the stack resolved Ubuntu's moving `current` SSM AMI parameter during an unrelated secret/IAM change. The prior host image was available, so the stack was restored from its retained raw UAT AMI and the UAT edge target was updated. After cleaning the database, a new encrypted image was created and pinned in `SPRING_UPGRADE_AMI_ID`; advance it only in a reviewed host-image change. This protects the host's local MySQL data from unrelated stack updates.

On 2026-11-28, at the user's direction, the `prs_dev` database from source `PRS-UAT` (`i-0720b0b18964dae7f`, account `865664998993`) was copied to the Spring host for realistic migration testing. The restored copy contains 29 tables, 1,068 user rows, and 9,196 client rows; treat it as sensitive financial and account data. It is a static copy, not a live database connection. Its compressed transfer object is in the isolated host's private, SSE-S3 encrypted transfer bucket with a seven-day lifecycle for rollback. The source staging object was deleted. The Spring host's 40 GiB EBS volume is encrypted with the member account's KMS key. The source UAT instance was returned to its original stopped state. The UAT and PROD application deployments were not changed.

The host stack and WAR are deployed in the new member account. Live SSM inspection on 2026-11-27 confirmed Ubuntu 24.04.5, Corretto 17.0.21.1, Tomcat 11.0.29, MySQL 8.0.46, and Apache 2.4.58; Tomcat, Apache, and MySQL were active. The public `/roadmap/about.html` and unauthenticated `/roadmap/login.html` routes both return HTTP 200. The first login failure was a Thymeleaf template exception caused by using a null `#httpServletRequest` context object in the shared header; the fix now uses the controller's `user` model attribute, and `/error` is publicly permitted so template errors remain visible.

A synthetic account in the isolated empty schema successfully authenticated and reached `/roadmap/prsWelcome.html` (HTTP 200). Its account settings and security pages returned HTTP 200. MFA enrollment returned HTTP 200 and rendered a QR image after the host was given its own randomly generated AES-256 key in Secrets Manager. The synthetic user, login records, TOTP row, and recovery rows were removed afterward. The database now contains the UAT clone described above. No UAT or PROD application deployment was changed.

Local UAT credentials are stored in the ignored, mode-600 `roadmap-website/uat.env` file. `direnv` loads them only on the `uat`, `spring-modernization`, or `spring-upgrade` branch in the website repo. The credentials belong to the account-local `roadmap-uat-developer` IAM user; they are not a profile scoped to an OU.

## Goal

Create a separate, reproducible host for the Spring and passkey modernization work. Keep current `PRS-UAT`, `PRS-PROD`, their DNS, and their deployments unchanged until the replacement host passes application and integration checks.

## Capacity and placement

- AWS placement: member account `678086717998` in the `UAT` OU; region `us-west-1`, matching the current environments.
- EC2 size: `m7i.large` (2 vCPU, 8 GiB).
- Expected on-demand Linux compute price at the 2026-11-20 AWS Price List query: about $85.85 per 730-hour month, before EBS, network, public IPv4, and logging. This is about $0.44/month more than the current `m4.large` compute rate.
- Name tag: `PRS-SPRING-UPGRADE`.
- Proposed isolated hostname: `spring-upgrade.roadmappartners.net`; do not create DNS or route traffic as part of initial host provisioning.
- Use the reviewed Canonical Ubuntu Server 24.04 LTS image pinned by `SPRING_UPGRADE_AMI_ID`, encrypted EBS, SSM access, and no SSH ingress. Do not resolve the moving `current` SSM image parameter on routine stack deploys. The stack uses the account's default VPC and public subnet for outbound access; its security group has no inbound rules.

## Runtime compatibility

The application branch targets Java 17 and a traditional WAR using Spring Framework 7.1, Spring Security 7.2, Spring Data JPA 4.2, Hibernate 7.4, Jakarta Servlet 6.1, and Thymeleaf 3.1. Current UAT and PROD remain on the known-good existing runtime.

The modernization host must use Apache Tomcat 11.0.x for Servlet 6.1. The current IaC baseline pins Tomcat 11.0.29 and verifies the official archive's SHA-512 digest. Install it at `/opt/tomcat/apache-tomcat-<version>` and keep `/opt/tomcat/latest` as the stable deploy path used by the Roadmap WAR's existing Makefile deployment workflow. Install `fontconfig` and `fonts-dejavu-core`; Jasper PDF filling fails on the bare Ubuntu image without fontconfig. Keep current UAT/PROD untouched during the transition.

Ubuntu 24.04 is selected because the current hosts already run Ubuntu and the official repositories provide MySQL 8.0. The live hosts have MySQL 8.0.42; Ubuntu 24.04 currently offers the patched 8.0.46 package. AWS lists Ubuntu Server 24.04 as tested with CodeDeploy agent 2.0.x and later.

## Deployment and operations

- Add a separate CDK app/stack entry point in this repository; leave the default `cdk.json` app and existing E2E stack alone. The modernization stack creates its CodeDeploy application and deployment group in the UAT member account.
- Provide explicit synth, deploy, status, and destroy Make targets for the named modernization stack. Deploy/destroy commands use the account credentials loaded from `uat.env` and `us-west-1` explicitly.
- Target only the `PRS-SPRING-UPGRADE` instance from CodeDeploy. Do not broaden the current `PRS-UAT` or `PRS-PROD` deployment groups or pipeline stages.
- Keep secrets out of AMIs, user data, and source. Resolve runtime settings through the documented Secrets Manager / IAM role path once the app's exact secret contract has been inventoried.
- The replacement UAT host uses `roadmap/uat/mfa-encryption-key` because it runs against a restored UAT database whose existing authenticator secrets were encrypted with that key. `make spring-upgrade-mfa-secret` securely copies the UAT key from the management account into the UAT sub-account; it does not print the key. CDK grants the host role only `secretsmanager:GetSecretValue` and `DescribeSecret` for that secret. Ansible writes the secret ID (never its value) into Tomcat's protected environment file. Do not reuse the PROD MFA key.
- Bootstrap logs and application logs to CloudWatch; retain an operator-controlled rollback to the current WAR/runtime and an explicit cleanup path for the temporary host.
- Do not configure a live connection from this host to the production database or enable SES. The instance role has no SES send permission and no write access to the shared `prsreports` bucket. Email suppression remains enabled. The host has no inbound rules or DNS; administer it through SSM. The copied UAT data is available only on this encrypted isolated host and its private seven-day transfer object. Remove the transfer object after the short rollback window and destroy or reseed the cloned database when realistic-data validation is complete.

## Validation gate before Spring changes

The first WAR deployment identified a missing `org.flywaydb:flyway-mysql` module at runtime; that dependency is now present. The empty test schema had invalid zero-date defaults for `Trial_End` and `Last_Login`; the fixture now matches the values from the existing cleanup migration. Spring Data then attempted to instantiate the generic `LegacyJpaRepository<T, ID>` as a concrete repository; the interface is now marked `@NoRepositoryBean`. An authenticated smoke check found additional legacy columns missing from the test fixture; `user_roles`, legacy user fields, and `client.temp` are now included. Login, account settings, security settings, and MFA QR enrollment have passed isolated-host smoke checks. All 22 packaged Jasper files load, all 21 JRXML files compile, a synthetic-data one-page Jasper fill/export succeeds, and Flying Saucer emits a valid PDF after the font packages were added. A synthetic registration POST returned 302 to login and persisted a BCrypt password; both registration emails were logged as suppressed. Registration GET checks pass for `/register.html` and `/rtaregister.html`; `/taxtrapregister.html` has no controller mapping and returns 404. SQL-backed report content remains unverified; keep external email/payment calls suppressed. No website cutover is authorized by these checks.

## Evidence and constraints

- Current host sizing, utilization sample, and rate comparison are recorded in the task-agent host provisioning task's `environment-identity-and-right-sizing-2026-11-20.md`.
- App runtime versions were read from `build.gradle` and its `javax.servlet` imports on 2026-11-20.
- AWS CodeDeploy lists Ubuntu Server 24.04 as tested for agent 2.0.x and later: https://docs.aws.amazon.com/codedeploy/latest/userguide/codedeploy-agent.html
- Canonical public Ubuntu 24.04 AMI metadata was resolved in `us-west-1`: the root device is `/dev/sda1`.
- [Ubuntu 24.04 MySQL Server package](https://packages.ubuntu.com/noble/mysql-server) currently provides MySQL 8.0.46.
- [Tomcat 11 migration guide](https://tomcat.apache.org/migration-11.0.html) — Java 17 minimum and Servlet 6.1 support.
- [Tomcat 11 version matrix](https://tomcat.apache.org/whichversion) — current supported release branch and specification level.
