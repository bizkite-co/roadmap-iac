import { CfnOutput, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as sns from 'aws-cdk-lib/aws-sns';
import * as subscriptions from 'aws-cdk-lib/aws-sns-subscriptions';
import * as path from 'path';

/** Records the SES settings and grants the application role API send access. */
export class SesOutboundMailStack extends Stack {
  static readonly fromAddress = 'support@retirementtaxanalyzer.com';
  static readonly configurationSetName = 'prs-default';
  static readonly regionName = 'us-west-1';
  static readonly applicationRoleName = 'AmazonSSMRoleForInstancesQuickSetup';

  constructor(scope: Construct, id: string, props?: StackProps) {
    super(scope, id, props);

    const applicationRole = iam.Role.fromRoleName(this, 'RoadmapApplicationInstanceRole',
      SesOutboundMailStack.applicationRoleName, { mutable: true });
    const senderIdentityArn = `arn:${this.partition}:ses:${SesOutboundMailStack.regionName}:${this.account}:identity/${SesOutboundMailStack.fromAddress}`;
    const configurationSetArn = `arn:${this.partition}:ses:${SesOutboundMailStack.regionName}:${this.account}:configuration-set/${SesOutboundMailStack.configurationSetName}`;

    applicationRole.addToPrincipalPolicy(new iam.PolicyStatement({
      sid: 'SendRoadmapMailWithSesApi',
      actions: ['ses:SendEmail'],
      resources: [senderIdentityArn, configurationSetArn],
      conditions: {
        StringEquals: {
          'ses:FromAddress': SesOutboundMailStack.fromAddress,
        },
      },
    }));

    new CfnOutput(this, 'SesRegion', { value: SesOutboundMailStack.regionName });
    new CfnOutput(this, 'SesFromAddress', { value: SesOutboundMailStack.fromAddress });
    new CfnOutput(this, 'SesConfigurationSet', { value: SesOutboundMailStack.configurationSetName });
    new CfnOutput(this, 'ApplicationRoleName', { value: SesOutboundMailStack.applicationRoleName });

    const sesEventsTopic = sns.Topic.fromTopicArn(
      this,
      'ExistingSesEventsTopic',
      `arn:aws:sns:${SesOutboundMailStack.regionName}:${this.account}:ses-email-events`,
    );
    const sesEventLogGroup = new logs.LogGroup(this, 'SesEmailEventLogGroup', {
      logGroupName: '/roadmap/prod/ses-email-events',
      retention: logs.RetentionDays.THREE_MONTHS,
      removalPolicy: RemovalPolicy.RETAIN,
    });
    const sesEventLogger = new lambda.Function(this, 'SesEmailEventLogger', {
      runtime: lambda.Runtime.PYTHON_3_12,
      handler: 'ses_email_event_logger.handler',
      code: lambda.Code.fromAsset(path.join(process.cwd(), 'lambda', 'ses-email-events')),
      timeout: Duration.seconds(15),
      memorySize: 128,
      logGroup: sesEventLogGroup,
    });
    sesEventsTopic.addSubscription(new subscriptions.LambdaSubscription(sesEventLogger));

    new CfnOutput(this, 'SesEmailEventLogGroupName', { value: sesEventLogGroup.logGroupName });
    new CfnOutput(this, 'SesEmailEventLoggerFunctionName', { value: sesEventLogger.functionName });
  }
}
