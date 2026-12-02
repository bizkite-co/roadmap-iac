import { RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as route53 from 'aws-cdk-lib/aws-route53';
import * as sns from 'aws-cdk-lib/aws-sns';
import { Construct } from 'constructs';

const ACCOUNT = '865664998993';
const ROADMAP_ZONE_ID = 'Z04879222BU448TUVC86H';
const RETIREMENT_TAX_ZONE_ID = 'Z0793299AG2CLVJ6NTM5';
const ROADMAP_ALARM_TOPIC_ARN = `arn:aws:sns:us-west-1:${ACCOUNT}:site-alarm-topic`;
const FINDINGS_BUS_NAME = 'RoadmapGuardDutyFindings';
const FINDINGS_BUS_ARN = `arn:aws:events:us-west-1:${ACCOUNT}:event-bus/${FINDINGS_BUS_NAME}`;

/**
 * DNSSEC signing keys must be in us-east-1. The same asymmetric KMS key can
 * sign both public hosted zones; registrar DS publication remains a separate,
 * deliberately manual operation after signing is healthy and TTLs expire.
 */
export class RoadmapDnssecStack extends Stack {
  constructor(scope: Construct, id: string, props: StackProps) {
    super(scope, id, props);

    const key = new kms.Key(this, 'DnssecSigningKey', {
      alias: 'alias/roadmap-route53-dnssec',
      description: 'Route 53 DNSSEC signing for roadmappartners.net and retirementtaxanalyzer.com',
      keySpec: kms.KeySpec.ECC_NIST_P256,
      keyUsage: kms.KeyUsage.SIGN_VERIFY,
      removalPolicy: RemovalPolicy.RETAIN,
    });
    key.addToResourcePolicy(new iam.PolicyStatement({
      sid: 'AllowRoute53DnssecSigning',
      principals: [new iam.ServicePrincipal('dnssec-route53.amazonaws.com')],
      actions: ['kms:DescribeKey', 'kms:GetPublicKey', 'kms:Sign'],
      resources: ['*'],
      conditions: {
        StringEquals: { 'aws:SourceAccount': ACCOUNT },
        ArnEquals: {
          'aws:SourceArn': [
            `arn:aws:route53:::hostedzone/${ROADMAP_ZONE_ID}`,
            `arn:aws:route53:::hostedzone/${RETIREMENT_TAX_ZONE_ID}`,
          ],
        },
      },
    }));
    key.addToResourcePolicy(new iam.PolicyStatement({
      sid: 'AllowRoute53DnssecGrant',
      principals: [new iam.ServicePrincipal('dnssec-route53.amazonaws.com')],
      actions: ['kms:CreateGrant'],
      resources: ['*'],
      conditions: {
        Bool: { 'kms:GrantIsForAWSResource': true },
        StringEquals: { 'aws:SourceAccount': ACCOUNT },
        ArnEquals: {
          'aws:SourceArn': [
            `arn:aws:route53:::hostedzone/${ROADMAP_ZONE_ID}`,
            `arn:aws:route53:::hostedzone/${RETIREMENT_TAX_ZONE_ID}`,
          ],
        },
      },
    }));

    for (const zone of [
      { id: 'RoadmapPartners', zoneId: ROADMAP_ZONE_ID, name: 'roadmappartners.net' },
      { id: 'RetirementTaxAnalyzer', zoneId: RETIREMENT_TAX_ZONE_ID, name: 'retirementtaxanalyzer.com' },
    ]) {
      const hostedZone = route53.HostedZone.fromHostedZoneAttributes(this, `${zone.id}Zone`, {
        hostedZoneId: zone.zoneId,
        zoneName: zone.name,
      });
      const ksk = new route53.CfnKeySigningKey(this, `${zone.id}Ksk`, {
        hostedZoneId: hostedZone.hostedZoneId,
        keyManagementServiceArn: key.keyArn,
        name: `${zone.id}DnssecKsk`,
        status: 'ACTIVE',
      });
      const signing = new route53.CfnDNSSEC(this, `${zone.id}DnssecSigning`, {
        hostedZoneId: hostedZone.hostedZoneId,
      });
      signing.node.addDependency(ksk);
    }

  }
}

/** Regional GuardDuty event routing, centralized into the existing alarm topic. */
export class RoadmapGuardDutyWestStack extends Stack {
  constructor(scope: Construct, id: string, props: StackProps) {
    super(scope, id, props);

    const bus = new events.EventBus(this, 'GuardDutyFindingsBus', { eventBusName: FINDINGS_BUS_NAME });
    bus.addToResourcePolicy(new iam.PolicyStatement({
      sid: 'AllowSameAccountRegionalForwarding',
      principals: [new iam.AccountPrincipal(ACCOUNT)],
      actions: ['events:PutEvents'],
      resources: [bus.eventBusArn],
    }));

    const alarmTopic = sns.Topic.fromTopicArn(this, 'ExistingRoadmapAlarmTopic', ROADMAP_ALARM_TOPIC_ARN);
    const findingsRule = new events.Rule(this, 'GuardDutyFindingsToAlarmTopic', {
      eventBus: bus,
      description: 'Deliver GuardDuty findings from us-west-1 and us-east-1 to the existing Roadmap operations alert topic.',
      eventPattern: { source: ['aws.guardduty'], detailType: ['GuardDuty Finding'] },
      targets: [new targets.SnsTopic(alarmTopic)],
    });

    // The topic is imported, so the SNS target cannot amend its policy itself.
    // Preserve the existing account-owner statement and authorize only this rule.
    new sns.CfnTopicPolicy(this, 'GuardDutyFindingsTopicPolicy', {
      topics: [ROADMAP_ALARM_TOPIC_ARN],
      policyDocument: {
        Version: '2012-10-17',
        Statement: [
          {
            Sid: 'ExistingOwnerAccess',
            Effect: 'Allow',
            Principal: { AWS: '*' },
            Action: [
              'SNS:GetTopicAttributes', 'SNS:SetTopicAttributes', 'SNS:AddPermission',
              'SNS:RemovePermission', 'SNS:DeleteTopic', 'SNS:Subscribe',
              'SNS:ListSubscriptionsByTopic', 'SNS:Publish',
            ],
            Resource: ROADMAP_ALARM_TOPIC_ARN,
            Condition: { StringEquals: { 'AWS:SourceOwner': ACCOUNT } },
          },
          {
            Sid: 'AllowGuardDutyEventBridgeRule',
            Effect: 'Allow',
            Principal: { Service: 'events.amazonaws.com' },
            Action: 'SNS:Publish',
            Resource: ROADMAP_ALARM_TOPIC_ARN,
            Condition: { ArnEquals: { 'aws:SourceArn': findingsRule.ruleArn } },
          },
        ],
      },
    });
  }
}

export class RoadmapGuardDutyEastStack extends Stack {
  constructor(scope: Construct, id: string, props: StackProps) {
    super(scope, id, props);

    const westBus = events.EventBus.fromEventBusArn(this, 'WestGuardDutyFindingsBus', FINDINGS_BUS_ARN);
    new events.Rule(this, 'ForwardGuardDutyFindingsWest', {
      description: 'Forward us-east-1 GuardDuty findings to the centralized us-west-1 operations alert route.',
      eventPattern: { source: ['aws.guardduty'], detailType: ['GuardDuty Finding'] },
      targets: [new targets.EventBus(westBus)],
    });
  }
}
