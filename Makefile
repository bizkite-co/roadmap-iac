#!/usr/bin/env bash
.PHONY: help
help: ## Display this help screen
	@echo "Available commands:"
	@awk 'BEGIN {FS = ":.*?## "}; /^[a-zA-Z_-]+:.*?## / {printf "  \033[32m%-20s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ==============================================================================
# Application Tasks
# ==============================================================================

.PHONY: install
install: ## Run NPM install
	@npm install

install-lambda: ## Install lambda pacakages
	@npm install --prefix lambda

.PHONY: test
test: ## Syntax-check shell embedded in the CDK buildspecs
	npm test

.PHONY: lint
lint: ## Flag JavaScript string escapes that do not survive into bash
	npm run lint

.PHONY: synth
synth: ## cdk synth
	@cdk synth

.PHONY: deploy
deploy: test lint synth ## Deploy the E2E test stack to AWS
	cdk deploy RoadmapE2ETestStack

.PHONY: deploy-uat-cloudfront
deploy-uat-cloudfront: spring-uat-edge-deploy ## Deploy the current UAT CloudFront edge stack in the UAT sub-account

.PHONY: deploy-uat-alb-routing
deploy-uat-alb-routing: ## Route UAT through the shared ALB using a UAT-only host rule
	AWS_PROFILE=$(AWS_PROFILE) AWS_REGION=us-west-1 npx cdk deploy -a 'npx ts-node bin/uat-alb-routing.ts' RoadmapUatAlbRoutingStack --require-approval never

.PHONY: deploy-prod-cloudfront-execution-role deploy-prod-cloudfront
deploy-prod-cloudfront-execution-role: ## Create the scoped CloudFormation role for PROD CloudFront updates
	AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws cloudformation deploy --stack-name RoadmapProdCloudFrontExecutionRoleStack --template-file templates/prod-cloudfront-execution-role.json --capabilities CAPABILITY_NAMED_IAM

deploy-prod-cloudfront: ## Deploy the PROD CloudFront ACM front door stack
	$(MAKE) deploy-prod-cloudfront-execution-role
	CDK_DEFAULT_ACCOUNT=865664998993 CDK_DEFAULT_REGION=$(AWS_REGION) npx cdk synth -a 'npx ts-node bin/prod-cloudfront.ts' RoadmapProdCloudFrontStack --output .cdk.staging/prod-cloudfront-cdk.out
	CFN_EXEC_ROLE_ARN=arn:aws:iam::865664998993:role/RoadmapProdCloudFrontExecutionRole AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) bash ./scripts/deploy-prod-cloudfront.sh .cdk.staging/prod-cloudfront-cdk.out/RoadmapProdCloudFrontStack.template.json
	AWS_PROFILE=westmonroe-support python3 ./scripts/attach-rta-security-headers.py

.PHONY: deploy-prod-host-refresh
deploy-prod-host-refresh: ## Deploy the Saturday PRS-PROD stop and start schedules
	@test -n "$(AWS_PROFILE)" || (echo "Set AWS_PROFILE=westmonroe-support to deploy the PROD host refresh schedule." && exit 1)
	AWS_PROFILE=$(AWS_PROFILE) AWS_REGION=us-west-1 npx cdk deploy -a 'npx ts-node bin/prod-host-refresh.ts' RoadmapProdHostRefreshStack --require-approval never --parameters BootstrapVersion=/cdk-bootstrap/hbt/version --previous-parameters false

.PHONY: update-e2e-secret
update-e2e-secret: ## Retired. The E2E user password is generated for each run and is not stored.
	./scripts/update-e2e-secret.sh

.PHONY: get-e2e-results
get-e2e-results: ## Get the last 3 E2E test results
	@./scripts/get-e2e-results.sh

.PHONY: get-e2e-logs
get-e2e-logs: ## Get the logs for the E2E test runner lambda
	@./scripts/get-e2e-logs.sh

.PHONY: run-schedule
run-schedule: ## Update the E2E test schedule to run in 30 seconds
	@./scripts/run-schedule.sh

.PHONY: list-schedules
list-schedules: ## List the E2E test schedules
	@./scripts/list-schedules.sh

.PHONY: list-runs
list-runs: ## List the last 10 runs of the E2E test lambda
	@LOG_GROUP_NAME="/roadmap/prod/roadmap-e2e-test-runner-log-group"; \
	echo "Fetching recent runs from log group $${LOG_GROUP_NAME}..."; \
	aws logs filter-log-events --log-group-name $${LOG_GROUP_NAME} --filter-pattern "START RequestId" --limit 10 --query 'events[].{Timestamp:timestamp, Message:message}' --output table
.PHONY: deploy-ses-mail
deploy-ses-mail: ## Deploy SES send permission and password-reset delivery event logging
	./node_modules/.bin/tsc --target ES2020 --module commonjs --esModuleInterop --skipLibCheck --outDir /tmp/roadmap-iac-ses-build lib/ses-outbound-mail-stack.ts bin/ses-outbound-mail.ts
	NODE_PATH=$(CURDIR)/node_modules cdk deploy -a 'NODE_PATH=$(CURDIR)/node_modules node /tmp/roadmap-iac-ses-build/bin/ses-outbound-mail.js' RoadmapSesOutboundMailStack --parameters BootstrapVersion=/cdk-bootstrap/hbt/version --require-approval never

.PHONY: get-ses-reset-events
get-ses-reset-events: ## Query recent SES reset submission/delivery events by Roadmap user ID
	@test -n "$(AWS_PROFILE)" || (echo "Set AWS_PROFILE=westmonroe-support." && exit 1)
	./scripts/get_ses_reset_events.sh "$(USER_ID)" "$(or $(HOURS),24)"

SECURITY_CAMPAIGN_BUILD := $(CURDIR)/.cdk.staging/security-campaign-build
SECURITY_CAMPAIGN_APP := NODE_PATH=$(CURDIR)/node_modules node $(SECURITY_CAMPAIGN_BUILD)/bin/security-campaign.js
.PHONY: security-campaign-build security-campaign-synth security-campaign-deploy security-campaign-start security-campaign-status security-campaign-stop
security-campaign-build: ## Compile the one-time security campaign infrastructure app
	./node_modules/.bin/tsc --target ES2020 --module commonjs --esModuleInterop --skipLibCheck --outDir $(SECURITY_CAMPAIGN_BUILD) lib/security-campaign-stack.ts bin/security-campaign.ts

security-campaign-synth: security-campaign-build ## Synthesize the durable email campaign infrastructure
	AWS_PROFILE=$(AWS_PROFILE) AWS_REGION=us-west-1 cdk synth -a '$(SECURITY_CAMPAIGN_APP)' RoadmapSecurityCampaignStack --output .cdk.staging/security-campaign-cdk.out

security-campaign-deploy: security-campaign-build ## Deploy the durable email campaign infrastructure
	AWS_PROFILE=$(AWS_PROFILE) AWS_REGION=us-west-1 cdk deploy -a '$(SECURITY_CAMPAIGN_APP)' RoadmapSecurityCampaignStack --require-approval never

security-campaign-start: ## Start the paced 24-hour campaign (usage: CAMPAIGN_ID=... RECIPIENT_COUNT=... CONFIRM_SEND=1 make security-campaign-start)
	@test "$(CONFIRM_SEND)" = "1" -a -n "$(CAMPAIGN_ID)" -a -n "$(RECIPIENT_COUNT)" || (echo "Set CAMPAIGN_ID, RECIPIENT_COUNT, and CONFIRM_SEND=1" && exit 1)
	@set -e; \
	STATE_MACHINE_ARN=$$(aws cloudformation describe-stacks --profile $(AWS_PROFILE) --region us-west-1 --stack-name RoadmapSecurityCampaignStack --query "Stacks[0].Outputs[?OutputKey=='CampaignStateMachineArn'].OutputValue | [0]" --output text); \
	INPUT=$$(printf '{"campaignId":"%s","index":0,"total":%s,"delaySeconds":156}' "$(CAMPAIGN_ID)" "$(RECIPIENT_COUNT)"); \
	aws stepfunctions start-execution --profile $(AWS_PROFILE) --region us-west-1 --state-machine-arn "$$STATE_MACHINE_ARN" --name "$(CAMPAIGN_ID)" --input "$$INPUT"

security-campaign-status: ## Describe the current campaign execution (usage: EXECUTION_ARN=... make security-campaign-status)
	@test -n "$(EXECUTION_ARN)" || (echo "Set EXECUTION_ARN=<Step Functions execution ARN>" && exit 1)
	aws stepfunctions describe-execution --profile $(AWS_PROFILE) --region us-west-1 --execution-arn "$(EXECUTION_ARN)" --query '{status:status,startDate:startDate,stopDate:stopDate,error:error,cause:cause}' --output table

security-campaign-stop: ## Stop the current campaign execution (usage: EXECUTION_ARN=... make security-campaign-stop)
	@test -n "$(EXECUTION_ARN)" || (echo "Set EXECUTION_ARN=<Step Functions execution ARN>" && exit 1)
	aws stepfunctions stop-execution --profile $(AWS_PROFILE) --region us-west-1 --execution-arn "$(EXECUTION_ARN)" --error OperatorStopped --cause "Stopped by campaign operator"

# Spring modernization host targets (isolated from the default E2E CDK app)
SPRING_UPGRADE_STACK := RoadmapSpringModernizationHostStack
SPRING_UPGRADE_BUILD := /tmp/roadmap-iac-spring-upgrade-build
SPRING_UPGRADE_APP := NODE_PATH=$(CURDIR)/node_modules node $(SPRING_UPGRADE_BUILD)/bin/spring-modernization-host.js
# Immutable host baseline from the Nov 29 UAT image; advance deliberately after
# testing a replacement image so ordinary stack updates preserve local MySQL.
SPRING_UPGRADE_AMI_ID ?= ami-055a3cb596e594fee
AWS_PROFILE ?= westmonroe-support
AWS_REGION ?= us-west-1
SPRING_UPGRADE_SUPPRESS_EMAIL_SEND ?= true
SPRING_UPGRADE_ENABLE_PASSKEYS ?= false
ifeq ($(SPRING_UPGRADE_ENABLE_PASSKEYS),true)
SPRING_UPGRADE_SPRING_PROFILES_ACTIVE := passkeys
SPRING_UPGRADE_WEBAUTHN_RP_ID := uat.roadmappartners.net
SPRING_UPGRADE_WEBAUTHN_ALLOWED_ORIGINS := https://uat.roadmappartners.net
else
SPRING_UPGRADE_SPRING_PROFILES_ACTIVE :=
SPRING_UPGRADE_WEBAUTHN_RP_ID :=
SPRING_UPGRADE_WEBAUTHN_ALLOWED_ORIGINS :=
endif
SPRING_UPGRADE_REQUIRE_APPROVAL ?= broadening
SPRING_UPGRADE_ANSIBLE_ENV := /tmp/roadmap-iac-ansible-venv
SPRING_UPGRADE_ANSIBLE_CACHE := /tmp/roadmap-iac-ansible-cache
SPRING_UPGRADE_ANSIBLE_COLLECTIONS := /tmp/roadmap-iac-ansible-collections
SPRING_UPGRADE_ANSIBLE_LOCAL_TEMP := /tmp/roadmap-iac-ansible-local-temp
SPRING_UAT_EDGE_BUILD := .cdk.staging/spring-uat-edge-build
SPRING_UAT_EDGE_APP := NODE_PATH=$(CURDIR)/node_modules node $(SPRING_UAT_EDGE_BUILD)/bin/spring-uat-edge.js
SPRING_UAT_EDGE_STACK := RoadmapSpringUatEdgeStack
SPRING_UAT_EDGE_ALIAS_MODE ?= uat
SPRING_UAT_EDGE_TEMPLATE := .cdk.staging/spring-uat-edge-cdk.out/$(SPRING_UAT_EDGE_STACK).template.json

.PHONY: spring-upgrade-build spring-upgrade-synth spring-upgrade-deploy spring-upgrade-mfa-secret spring-upgrade-ansible-install spring-upgrade-configure spring-upgrade-destroy
spring-upgrade-build: ## Compile the isolated Spring modernization CDK app into /tmp
	./node_modules/.bin/tsc --target ES2020 --module commonjs --esModuleInterop --skipLibCheck --outDir $(SPRING_UPGRADE_BUILD) lib/spring-modernization-host-stack.ts bin/spring-modernization-host.ts

spring-upgrade-synth: spring-upgrade-build ## Synthesize the isolated Spring modernization host (reads the UAT account's default VPC)
	AWS_REGION=$(AWS_REGION) SPRING_UPGRADE_AMI_ID=$(SPRING_UPGRADE_AMI_ID) cdk synth -a '$(SPRING_UPGRADE_APP)' $(SPRING_UPGRADE_STACK) --output /tmp/roadmap-iac-spring-upgrade-cdk.out

spring-upgrade-deploy: spring-upgrade-synth ## Create the isolated Spring modernization host (starts recurring AWS charges)
	AWS_REGION=$(AWS_REGION) ./scripts/deploy-spring-upgrade-host.sh /tmp/roadmap-iac-spring-upgrade-cdk.out/$(SPRING_UPGRADE_STACK).template.json

spring-upgrade-mfa-secret: ## Copy the existing UAT MFA encryption key into the UAT sub-account
	./scripts/import-spring-upgrade-uat-mfa-key.sh

spring-upgrade-ansible-install: ## Install the locked Ansible controller environment and AWS collection
	UV_CACHE_DIR=$(SPRING_UPGRADE_ANSIBLE_CACHE) UV_PROJECT_ENVIRONMENT=$(SPRING_UPGRADE_ANSIBLE_ENV) uv sync --project dev-ops/ansible --locked
	UV_CACHE_DIR=$(SPRING_UPGRADE_ANSIBLE_CACHE) UV_PROJECT_ENVIRONMENT=$(SPRING_UPGRADE_ANSIBLE_ENV) ANSIBLE_COLLECTIONS_PATH=$(SPRING_UPGRADE_ANSIBLE_COLLECTIONS) uv run --project dev-ops/ansible --locked ansible-galaxy collection install -p $(SPRING_UPGRADE_ANSIBLE_COLLECTIONS) -r dev-ops/ansible/spring-upgrade-requirements.yml

spring-upgrade-configure: spring-upgrade-ansible-install ## Apply the idempotent Ansible baseline over SSM to PRS-SPRING-UPGRADE
	@command -v session-manager-plugin >/dev/null || { echo "Install the AWS Session Manager plugin before configuring the host." >&2; exit 1; }
	@bucket=$$(AWS_REGION=$(AWS_REGION) aws cloudformation describe-stacks --stack-name $(SPRING_UPGRADE_STACK) --query "Stacks[0].Outputs[?OutputKey=='AnsibleTransferBucketName'].OutputValue | [0]" --output text); \
	  test -n "$$bucket" -a "$$bucket" != "None" || { echo 'Deploy the host stack first.' >&2; exit 1; }; \
	  inventory=$$(UV_CACHE_DIR=$(SPRING_UPGRADE_ANSIBLE_CACHE) UV_PROJECT_ENVIRONMENT=$(SPRING_UPGRADE_ANSIBLE_ENV) ANSIBLE_COLLECTIONS_PATH=$(SPRING_UPGRADE_ANSIBLE_COLLECTIONS) AWS_DEFAULT_REGION=$(AWS_REGION) uv run --project dev-ops/ansible --locked ansible-inventory -i dev-ops/ansible/spring-upgrade.aws_ec2.yml --list) || exit; \
	  printf '%s' "$$inventory" | python3 -c 'import json,sys; data=json.load(sys.stdin); hosts=data.get("aws_ec2",{}).get("hosts",[]); sys.exit(0 if hosts else 1)' || { echo 'No running PRS-SPRING-UPGRADE instance is present in the AWS inventory.' >&2; exit 1; }; \
	  UV_CACHE_DIR=$(SPRING_UPGRADE_ANSIBLE_CACHE) UV_PROJECT_ENVIRONMENT=$(SPRING_UPGRADE_ANSIBLE_ENV) ANSIBLE_COLLECTIONS_PATH=$(SPRING_UPGRADE_ANSIBLE_COLLECTIONS) ANSIBLE_LOCAL_TEMP=$(SPRING_UPGRADE_ANSIBLE_LOCAL_TEMP) AWS_DEFAULT_REGION=$(AWS_REGION) ANSIBLE_INVENTORY_UNPARSED_IS_FAILED=true uv run --project dev-ops/ansible --locked ansible-playbook -i dev-ops/ansible/spring-upgrade.aws_ec2.yml dev-ops/ansible/spring-upgrade-playbook.yml -e "ansible_aws_ssm_bucket_name=$$bucket" -e "suppress_email_send=$(SPRING_UPGRADE_SUPPRESS_EMAIL_SEND)" -e "spring_profiles_active=$(SPRING_UPGRADE_SPRING_PROFILES_ACTIVE)" -e "roadmap_webauthn_rp_id=$(SPRING_UPGRADE_WEBAUTHN_RP_ID)" -e "roadmap_webauthn_allowed_origins=$(SPRING_UPGRADE_WEBAUTHN_ALLOWED_ORIGINS)"

.PHONY: spring-upgrade-configure-passkeys-uat
spring-upgrade-configure-passkeys-uat: ## Persist UAT-only Passkeys settings through Ansible
	$(MAKE) spring-upgrade-configure SPRING_UPGRADE_ENABLE_PASSKEYS=true

spring-upgrade-destroy: spring-upgrade-build ## Destroy the isolated host stack and its temporary Ansible transfer bucket
	AWS_REGION=$(AWS_REGION) cdk destroy -a '$(SPRING_UPGRADE_APP)' $(SPRING_UPGRADE_STACK)

SPRING_PROD_CUTOVER_STATE ?= .state/uat-image-blue-green-final.json
SPRING_IMAGE_TRANSFER_BUILD := .cdk.staging/spring-image-transfer-key-build
SPRING_IMAGE_TRANSFER_APP := NODE_PATH=$(CURDIR)/node_modules node $(SPRING_IMAGE_TRANSFER_BUILD)/bin/spring-image-transfer-key.js
SPRING_IMAGE_TRANSFER_STACK := RoadmapSpringImageTransferKeyStack
.PHONY: spring-image-transfer-key-build spring-image-transfer-key-synth spring-image-transfer-key-deploy
spring-image-transfer-key-build: ## Compile the temporary cross-account AMI transfer key stack
	mkdir -p $(SPRING_IMAGE_TRANSFER_BUILD)
	./node_modules/.bin/tsc --target ES2020 --module commonjs --esModuleInterop --skipLibCheck --outDir $(SPRING_IMAGE_TRANSFER_BUILD) lib/spring-image-transfer-key-stack.ts bin/spring-image-transfer-key.ts

spring-image-transfer-key-synth: spring-image-transfer-key-build ## Synthesize the UAT-scoped temporary AMI transfer key
	set -a; . ../roadmap-website/uat.env; set +a; \
	  AWS_REGION=$(AWS_REGION) cdk synth -a '$(SPRING_IMAGE_TRANSFER_APP)' $(SPRING_IMAGE_TRANSFER_STACK) --output .cdk.staging/spring-image-transfer-key-cdk.out

spring-image-transfer-key-deploy: spring-image-transfer-key-synth ## Deploy the temporary UAT key that permits PROD to copy only shared AMIs
	set -a; . ../roadmap-website/uat.env; set +a; \
	  AWS_REGION=$(AWS_REGION) ./scripts/deploy-spring-image-transfer-key.sh .cdk.staging/spring-image-transfer-key-cdk.out/$(SPRING_IMAGE_TRANSFER_STACK).template.json

SPRING_PROD_GREEN_STACK := RoadmapSpringProdGreenHostStack
SPRING_PROD_GREEN_BUILD := .cdk.staging/spring-prod-green-build
SPRING_PROD_GREEN_APP := NODE_PATH=$(CURDIR)/node_modules node $(SPRING_PROD_GREEN_BUILD)/bin/spring-prod-green-host.js
SPRING_PROD_GREEN_AMI_ID ?= $(shell python3 -c 'import json; print(json.load(open("$(SPRING_PROD_CUTOVER_STATE)"))["prod_ami_id"])' 2>/dev/null)
SPRING_PROD_GREEN_ENABLE_PROD_PERMISSIONS ?= false
SPRING_PROD_GREEN_ENABLE_PASSKEYS ?= false
ifeq ($(SPRING_PROD_GREEN_ENABLE_PASSKEYS),true)
ifneq ($(SPRING_PROD_GREEN_ENABLE_PROD_PERMISSIONS),true)
$(error SPRING_PROD_GREEN_ENABLE_PASSKEYS=true requires SPRING_PROD_GREEN_ENABLE_PROD_PERMISSIONS=true)
endif
SPRING_PROD_GREEN_RUNTIME_MODE := cutover-ready-passkeys
else ifeq ($(SPRING_PROD_GREEN_ENABLE_PROD_PERMISSIONS),true)
SPRING_PROD_GREEN_RUNTIME_MODE := cutover-ready
else
SPRING_PROD_GREEN_RUNTIME_MODE := test-safe
endif
.PHONY: spring-prod-green-build spring-prod-green-synth spring-prod-green-deploy spring-prod-green-status spring-prod-green-start spring-prod-green-stop spring-prod-enable-passkeys spring-prod-enable-authorize-net uat-image-blue-green-sync-db
spring-prod-green-build: ## Compile the candidate-only PROD green host stack
	mkdir -p $(SPRING_PROD_GREEN_BUILD)
	./node_modules/.bin/tsc --target ES2020 --module commonjs --esModuleInterop --skipLibCheck --outDir $(SPRING_PROD_GREEN_BUILD) lib/spring-prod-green-host-stack.ts bin/spring-prod-green-host.ts

spring-prod-green-synth: spring-prod-green-build ## Synthesize the PROD green host with the PROD account profile (no listener changes)
	@test -n "$(SPRING_PROD_GREEN_AMI_ID)" || { echo 'Run make uat-image-blue-green-copy first or set SPRING_PROD_GREEN_AMI_ID.' >&2; exit 1; }
	AWS_PROFILE=westmonroe-support AWS_ACCOUNT_ID=865664998993 AWS_REGION=$(AWS_REGION) SPRING_PROD_GREEN_AMI_ID=$(SPRING_PROD_GREEN_AMI_ID) SPRING_PROD_GREEN_ENABLE_PROD_PERMISSIONS=$(SPRING_PROD_GREEN_ENABLE_PROD_PERMISSIONS) cdk synth -a '$(SPRING_PROD_GREEN_APP)' $(SPRING_PROD_GREEN_STACK) --output .cdk.staging/spring-prod-green-cdk.out

spring-prod-green-deploy: spring-prod-green-synth ## Launch isolated green host and target group in PROD; leaves the live listener untouched
	AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) ./scripts/deploy-spring-prod-green-host.sh .cdk.staging/spring-prod-green-cdk.out/$(SPRING_PROD_GREEN_STACK).template.json
	AWS_PROFILE=westmonroe-support python3 scripts/configure_prod_green_runtime.py $(SPRING_PROD_GREEN_RUNTIME_MODE)

spring-prod-green-status: ## Show the PROD green stack and its instance/target group outputs
	AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws cloudformation describe-stacks --stack-name $(SPRING_PROD_GREEN_STACK) --query 'Stacks[0].{Status:StackStatus,Outputs:Outputs}' --output json

spring-prod-green-start: ## Start the isolated green candidate and wait for ALB health
	@set -e; instance=$$(AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws ec2 describe-instances --filters Name=tag:Name,Values=PRS-PROD-GREEN Name=instance-state-name,Values=stopped --query 'Reservations[].Instances[].InstanceId|[0]' --output text); \
	  if [ "$$instance" != "None" ]; then AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws ec2 start-instances --instance-ids $$instance >/dev/null; else instance=$$(AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws ec2 describe-instances --filters Name=tag:Name,Values=PRS-PROD-GREEN Name=instance-state-name,Values=running --query 'Reservations[].Instances[].InstanceId|[0]' --output text); fi; \
	  test -n "$$instance" -a "$$instance" != "None" || { echo 'No stopped/running PRS-PROD-GREEN instance found.' >&2; exit 1; }; \
	  AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws ec2 wait instance-status-ok --instance-ids $$instance; \
	  target=$$(AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws cloudformation describe-stacks --stack-name $(SPRING_PROD_GREEN_STACK) --query 'Stacks[0].Outputs[?OutputKey==`GreenTargetGroupArn`].OutputValue|[0]' --output text); \
	  AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws elbv2 wait target-in-service --target-group-arn $$target --targets Id=$$instance; \
	  echo 'Green candidate is healthy at https://green-candidate.roadmappartners.net'

spring-prod-green-stop: ## Stop the isolated green candidate after candidate testing
	@instance=$$(AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws ec2 describe-instances --filters Name=tag:Name,Values=PRS-PROD-GREEN Name=instance-state-name,Values=running --query 'Reservations[].Instances[].InstanceId' --output text); \
	  if [ -n "$$instance" ] && [ "$$instance" != "None" ]; then AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) aws ec2 stop-instances --instance-ids $$instance; else echo 'Green candidate is already stopped.'; fi

spring-prod-enable-passkeys: ## Maintenance-window only: enable PROD Passkeys on the active host and restart Tomcat
	AWS_PROFILE=westmonroe-support python3 scripts/configure_prod_green_runtime.py prod-active-passkeys

spring-prod-enable-authorize-net: ## Maintenance-window only: switch active PROD checkout to the verified live Authorize.Net account and restart Tomcat
	AWS_PROFILE=westmonroe-support python3 scripts/configure_prod_green_runtime.py prod-active

.PHONY: spring-prod-sync-role-tags
spring-prod-sync-role-tags: ## Reconcile PROD-ACTIVE / PROD-STANDBY EC2 tags from the live ALB listener
	AWS_PROFILE=westmonroe-support python3 scripts/prod_green_cutover.py sync-tags

uat-image-blue-green-sync-db: ## Copy a consistent encrypted PROD DB dump into the isolated PROD green candidate
	AWS_PROFILE=westmonroe-support AWS_REGION=$(AWS_REGION) python3 scripts/uat_image_blue_green.py sync-db --state-file '$(SPRING_PROD_CUTOVER_STATE)'

.PHONY: uat-image-blue-green-plan uat-image-blue-green-prepare uat-image-blue-green-copy
uat-image-blue-green-plan: ## Read-only preflight for the UAT-image blue-green PROD cutover
	set -a; . ../roadmap-website/uat.env; set +a; \
	  python3 scripts/uat_image_blue_green.py plan --state-file '$(SPRING_PROD_CUTOVER_STATE)'

uat-image-blue-green-prepare: ## Create a UAT-local sanitized AMI from an isolated clone (does not touch PROD traffic)
	set -a; . ../roadmap-website/uat.env; set +a; \
	  python3 scripts/uat_image_blue_green.py prepare --state-file '$(SPRING_PROD_CUTOVER_STATE)'

uat-image-blue-green-copy: ## Re-encrypt the sanitized AMI and copy it into the PROD account
	set -a; . ../roadmap-website/uat.env; set +a; \
	  python3 scripts/uat_image_blue_green.py copy --state-file '$(SPRING_PROD_CUTOVER_STATE)'

.PHONY: prod-green-cutover-preflight prod-green-rehearse-db-sync prod-green-cutover prod-green-rollback prod-green-align-db-password
prod-green-cutover-preflight: ## Read-only validation of the PROD green cutover gates
	PROD_GREEN_ENABLE_PASSKEYS=$(SPRING_PROD_GREEN_ENABLE_PASSKEYS) AWS_PROFILE=westmonroe-support python3 scripts/prod_green_cutover.py preflight

prod-green-rehearse-db-sync: ## Restore green's isolated PROD DB copy onto itself and verify reconciliation; no PROD traffic switch
	AWS_PROFILE=westmonroe-support python3 scripts/prod_green_cutover.py rehearse-db-sync

prod-green-align-db-password: ## Align only the isolated PROD-green local MySQL app password from Secrets Manager
	AWS_PROFILE=westmonroe-support python3 scripts/align_prod_green_db_password.py

prod-green-cutover: ## Pause writes, reconcile the PROD DB, switch to green, and verify (interactive)
	PROD_GREEN_ENABLE_PASSKEYS=$(SPRING_PROD_GREEN_ENABLE_PASSKEYS) AWS_PROFILE=westmonroe-support python3 scripts/prod_green_cutover.py cutover

prod-green-rollback: ## Pause green writes, reconcile green DB back to blue, then restore blue traffic (interactive)
	AWS_PROFILE=westmonroe-support python3 scripts/prod_green_cutover.py rollback

.PHONY: spring-uat-edge-build spring-uat-edge-synth spring-uat-edge-deploy
spring-uat-edge-build: ## Compile the UAT-account HTTPS ingress stack
	mkdir -p $(SPRING_UAT_EDGE_BUILD)
	./node_modules/.bin/tsc --target ES2020 --module commonjs --esModuleInterop --skipLibCheck --outDir $(SPRING_UAT_EDGE_BUILD) lib/spring-uat-edge-stack.ts bin/spring-uat-edge.ts

spring-uat-edge-synth: spring-uat-edge-build ## Synthesize the Spring UAT ALB and CloudFront distribution
	. ../roadmap-website/uat.env && AWS_REGION=$(AWS_REGION) cdk synth -a '$(SPRING_UAT_EDGE_APP)' $(SPRING_UAT_EDGE_STACK) -c aliasMode=$(SPRING_UAT_EDGE_ALIAS_MODE) --output .cdk.staging/spring-uat-edge-cdk.out

spring-uat-edge-deploy: spring-uat-edge-synth ## Deploy the Spring UAT ALB and CloudFront distribution in the UAT sub-account
	. ../roadmap-website/uat.env && AWS_REGION=$(AWS_REGION) ./scripts/deploy-spring-uat-edge.sh $(SPRING_UAT_EDGE_TEMPLATE) $(SPRING_UAT_EDGE_ALIAS_MODE)

.PHONY: notify-spend-alarm-synth notify-spend-alarm-deploy
notify-spend-alarm-synth: ## Synthesize the PROD Notify spend alarm stack without AWS changes
	./scripts/deploy-notify-spend-alarm.sh --synth-only

notify-spend-alarm-deploy: ## Deploy the 60% Notify spend alarm after calculating from the enforced cap
	./scripts/deploy-notify-spend-alarm.sh

.PHONY: assessment-dns-plan assessment-dns-apply
assessment-dns-plan: ## Show reviewed assessment DNS changes without applying them
	AWS_PROFILE=westmonroe-support python3 scripts/apply_assessment_dns_updates.py

assessment-dns-apply: ## Remove the stale hostname and apply reviewed CAA/DMARC Route 53 changes
	AWS_PROFILE=westmonroe-support python3 scripts/apply_assessment_dns_updates.py --apply

.PHONY: assessment-security-synth assessment-security-deploy audit-archive-check cloudtrail-validation-enable
ASSESSMENT_SECURITY_APP := npx ts-node bin/assessment-security.ts
ASSESSMENT_SECURITY_OUT := .cdk.staging/assessment-security-cdk.out
ASSESSMENT_SECURITY_CFN_OUT := .cdk.staging/assessment-security-cloudformation

assessment-security-synth: ## Synthesize Route 53 DNSSEC and GuardDuty finding routes
	cdk synth -a '$(ASSESSMENT_SECURITY_APP)' --output $(ASSESSMENT_SECURITY_OUT)
	python3 scripts/prepare-assessment-security-cfn.py $(ASSESSMENT_SECURITY_OUT) $(ASSESSMENT_SECURITY_CFN_OUT)

assessment-security-deploy: assessment-security-synth ## Deploy DNSSEC signing and central GuardDuty alert routing (does not publish registrar DS records)
	@test -n "$(AWS_PROFILE)" || (echo "Set AWS_PROFILE=westmonroe-support" && exit 1)
	AWS_PROFILE=$(AWS_PROFILE) aws cloudformation deploy --region us-east-1 --stack-name RoadmapDnssecStack --template-file $(ASSESSMENT_SECURITY_CFN_OUT)/RoadmapDnssecStack.template.json --capabilities CAPABILITY_IAM
	AWS_PROFILE=$(AWS_PROFILE) aws cloudformation deploy --region us-west-1 --stack-name RoadmapGuardDutyWestStack --template-file $(ASSESSMENT_SECURITY_CFN_OUT)/RoadmapGuardDutyWestStack.template.json --capabilities CAPABILITY_IAM
	AWS_PROFILE=$(AWS_PROFILE) aws cloudformation deploy --region us-east-1 --stack-name RoadmapGuardDutyEastStack --template-file $(ASSESSMENT_SECURITY_CFN_OUT)/RoadmapGuardDutyEastStack.template.json --capabilities CAPABILITY_IAM

audit-archive-check: ## Retrieve a CloudTrail object older than one year and report the live trail/archive settings
	@test -n "$(AWS_PROFILE)" || (echo "Set AWS_PROFILE=westmonroe-support" && exit 1)
	AWS_PROFILE=$(AWS_PROFILE) python3 scripts/verify-audit-archive.py

cloudtrail-validation-enable: ## Enable CloudTrail digest validation on the existing multi-region management-events trail
	@test -n "$(AWS_PROFILE)" || (echo "Set AWS_PROFILE=westmonroe-support" && exit 1)
	AWS_PROFILE=$(AWS_PROFILE) aws cloudtrail update-trail --name management-events --enable-log-file-validation --region us-west-1
