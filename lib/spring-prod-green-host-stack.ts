import { CfnOutput, Duration, RemovalPolicy, Stack, StackProps, Tags } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as elbv2 from 'aws-cdk-lib/aws-elasticloadbalancingv2';
import * as targets from 'aws-cdk-lib/aws-elasticloadbalancingv2-targets';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import * as codedeploy from 'aws-cdk-lib/aws-codedeploy';

const PROD_ACCOUNT = '865664998993';
const PROD_VPC_ID = 'vpc-45b01b23';
const PROD_ALB_SECURITY_GROUP_ID = 'sg-0311876dcdc8d6a4b';
const PROD_ARTIFACT_BUCKET = 'roadmappipelinestack-artifactbucket7410c9ef-ark0izfcy6r5';
const PROD_ALB_LISTENER_ARN = 'arn:aws:elasticloadbalancing:us-west-1:865664998993:listener/app/roadmap-prod-origin/7d58f577938979e6/8c1931789c79935b';
const GREEN_CANDIDATE_HOST = 'green-candidate.roadmappartners.net';
const CODEDEPLOY_SERVICE_ROLE_ARN = 'arn:aws:iam::865664998993:role/RoadmapPipelineStack-CodeDeployDeploymentGroupPRODR-nAfH1gCTdjO6';

export interface SpringProdGreenHostStackProps extends StackProps {
  amiId: string;
  enableProductionIntegrations: boolean;
}

/** Candidate-only PROD host. No public listener action is changed by this stack. */
export class SpringProdGreenHostStack extends Stack {
  constructor(scope: Construct, id: string, props: SpringProdGreenHostStackProps) {
    super(scope, id, props);
    if (this.account !== PROD_ACCOUNT) {
      throw new Error(`PROD green host may only be deployed in ${PROD_ACCOUNT}; got ${this.account}.`);
    }

    const vpc = ec2.Vpc.fromLookup(this, 'ProdVpc', { vpcId: PROD_VPC_ID });
    const albSecurityGroup = ec2.SecurityGroup.fromSecurityGroupId(
      this,
      'ProdAlbSecurityGroup',
      PROD_ALB_SECURITY_GROUP_ID,
      { mutable: false },
    );
    const securityGroup = new ec2.SecurityGroup(this, 'GreenSecurityGroup', {
      vpc,
      description: 'Spring cutover green candidate; Apache is reachable only from the PROD ALB.',
      allowAllOutbound: true,
    });
    securityGroup.addIngressRule(albSecurityGroup, ec2.Port.tcp(80), 'PROD ALB to green Apache');

    const role = new iam.Role(this, 'GreenInstanceRole', {
      roleName: 'RoadmapProdGreenInstanceRole',
      assumedBy: new iam.ServicePrincipal('ec2.amazonaws.com'),
      description: 'Temporary least-privilege role for the PROD green cutover candidate.',
      managedPolicies: [
        iam.ManagedPolicy.fromAwsManagedPolicyName('AmazonSSMManagedInstanceCore'),
        iam.ManagedPolicy.fromAwsManagedPolicyName('CloudWatchAgentServerPolicy'),
      ],
    });

    const mfaKey = secretsmanager.Secret.fromSecretNameV2(this, 'ProdMfaEncryptionKey', 'roadmap/prod/mfa-encryption-key');
    mfaKey.grantRead(role);
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'ReadOnlyCodeDeployArtifactAccess',
      actions: ['s3:GetObject', 's3:GetObjectVersion', 's3:ListBucket'],
      resources: [
        `arn:aws:s3:::${PROD_ARTIFACT_BUCKET}`,
        `arn:aws:s3:::${PROD_ARTIFACT_BUCKET}/*`,
      ],
    }));

    if (props.enableProductionIntegrations) {
      const databasePassword = secretsmanager.Secret.fromSecretNameV2(this, 'ProdDatabasePassword', 'roadmap/prod/mysql-password');
      databasePassword.grantRead(role);
      const authorizeNet = secretsmanager.Secret.fromSecretNameV2(this, 'ProdAuthorizeNet', 'roadmap/prod/authorize-net');
      authorizeNet.grantRead(role);
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'WriteProductionBackups',
        actions: ['s3:PutObject', 's3:GetObject', 's3:ListBucket'],
        resources: ['arn:aws:s3:::prs-prod-backups', 'arn:aws:s3:::prs-prod-backups/db/*'],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'WriteProductionReports',
        actions: ['s3:PutObject'],
        resources: ['arn:aws:s3:::prsreports/calculation-records/*'],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'WriteProductionTomcatLogs',
        actions: ['s3:PutObject'],
        resources: ['arn:aws:s3:::higginbotham-prs-logs/tomcat/*'],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'SendProductionEmail',
        actions: ['ses:SendEmail'],
        resources: [
          'arn:aws:ses:us-west-1:865664998993:identity/support@retirementtaxanalyzer.com',
          'arn:aws:ses:us-west-1:865664998993:configuration-set/prs-default',
        ],
        conditions: { StringEquals: { 'ses:FromAddress': 'support@retirementtaxanalyzer.com' } },
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'PublishProductionSupportChat',
        actions: ['sns:Publish'],
        resources: ['arn:aws:sns:us-west-1:865664998993:SupportChatTopic'],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'SendProductionSmsMfa',
        actions: ['sms-voice:SendNotifyTextMessage'],
        resources: ['arn:aws:sms-voice:us-west-1:865664998993:notify-configuration/notify-247b108582bd4b759babbf5302624959'],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'EncryptProductionDatabaseBackups',
        actions: ['kms:Decrypt', 'kms:Encrypt', 'kms:GenerateDataKey*', 'kms:ReEncrypt*', 'kms:DescribeKey'],
        resources: ['arn:aws:kms:us-east-1:865664998993:key/498c50f6-7d4f-4c1c-bd0f-58a7b72e5586'],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'DecryptProductionMfaKey',
        actions: ['kms:Decrypt'],
        resources: ['arn:aws:kms:us-west-1:865664998993:key/b85dc990-64ba-4491-aa7b-0a47be4d79a3'],
      }));
    }
    // E2E report generation may upload files. Keep the rehearsal isolated in a
    // dedicated prefix; no SES, SMS, SNS, backup, or shared-production writes.
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'WriteOnlyGreenCandidateReports',
      actions: ['s3:PutObject'],
      resources: ['arn:aws:s3:::prsreports/calculation-records/PRS-PROD-GREEN/*'],
    }));

    const instance = new ec2.Instance(this, 'GreenHost', {
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
      associatePublicIpAddress: true,
      instanceType: ec2.InstanceType.of(ec2.InstanceClass.M7I, ec2.InstanceSize.LARGE),
      machineImage: ec2.MachineImage.genericLinux({ 'us-west-1': props.amiId }),
      role,
      securityGroup,
      requireImdsv2: true,
      blockDevices: [{
        deviceName: '/dev/sda1',
        volume: ec2.BlockDeviceVolume.ebs(40, {
          encrypted: true,
          volumeType: ec2.EbsDeviceVolumeType.GP3,
          deleteOnTermination: true,
        }),
      }],
    });

    const envFile = '/etc/default/roadmap-spring-upgrade';
    const userData = instance.userData;
    userData.addCommands(
      'set -eu',
      'systemctl stop tomcat || true',
      `if [ -f ${envFile} ]; then`,
      `  sed -i -E 's/^MACHINE_ROLE=.*/MACHINE_ROLE=PRS-PROD-GREEN/; s/^SUPPRESS_EMAIL_SEND=.*/SUPPRESS_EMAIL_SEND=true/; s#^MFA_ENCRYPTION_KEY_SECRET_ID=.*#MFA_ENCRYPTION_KEY_SECRET_ID=roadmap/prod/mfa-encryption-key#' ${envFile}`,
      'fi',
      'systemctl restart tomcat',
    );

    Tags.of(instance).add('Name', 'PRS-PROD-GREEN');
    Tags.of(instance).add('Environment', 'PROD-CUTOVER');
    Tags.of(instance).add('ManagedBy', 'roadmap-iac');

    const targetGroup = new elbv2.ApplicationTargetGroup(this, 'GreenTargetGroup', {
      vpc,
      targetType: elbv2.TargetType.INSTANCE,
      protocol: elbv2.ApplicationProtocol.HTTP,
      port: 80,
      targets: [new targets.InstanceIdTarget(instance.instanceId, 80)],
      healthCheck: {
        path: '/roadmap/login.html',
        healthyHttpCodes: '200-399',
        interval: Duration.seconds(20),
        timeout: Duration.seconds(5),
        healthyThresholdCount: 2,
        unhealthyThresholdCount: 3,
      },
    });

    new logs.LogGroup(this, 'GreenTomcatLogGroup', {
      logGroupName: '/roadmap/prod-green/tomcat',
      retention: logs.RetentionDays.ONE_YEAR,
      removalPolicy: RemovalPolicy.RETAIN,
    });

    new CfnOutput(this, 'GreenInstanceId', { value: instance.instanceId });
    new CfnOutput(this, 'GreenSecurityGroupId', { value: securityGroup.securityGroupId });
    new CfnOutput(this, 'GreenTargetGroupArn', { value: targetGroup.targetGroupArn });
    new CfnOutput(this, 'GreenInstanceRoleName', { value: role.roleName });
    new CfnOutput(this, 'ProductionIntegrationsEnabled', {
      value: props.enableProductionIntegrations ? 'true' : 'false',
    });
    new CfnOutput(this, 'ProdAlbListenerArn', {
      value: PROD_ALB_LISTENER_ARN,
    });
    new CfnOutput(this, 'GreenCandidateUrl', { value: `https://${GREEN_CANDIDATE_HOST}` });

    const greenDeploymentGroup = new codedeploy.CfnDeploymentGroup(this, 'GreenCodeDeployGroup', {
      applicationName: 'RoadmapWebApp',
      deploymentGroupName: 'RoadmapWebApp-PROD-GREEN',
      serviceRoleArn: CODEDEPLOY_SERVICE_ROLE_ARN,
      deploymentConfigName: 'CodeDeployDefault.OneAtATime',
      ec2TagFilters: [{ key: 'Name', value: 'PRS-PROD-GREEN', type: 'KEY_AND_VALUE' }],
      autoRollbackConfiguration: {
        enabled: true,
        events: ['DEPLOYMENT_FAILURE'],
      },
      deploymentStyle: {
        deploymentType: 'IN_PLACE',
        deploymentOption: 'WITHOUT_TRAFFIC_CONTROL',
      },
    });
    new CfnOutput(this, 'GreenCodeDeployDeploymentGroup', {
      value: greenDeploymentGroup.deploymentGroupName!,
    });

    // Host-header routing is isolated from the listener's default blue action.
    new elbv2.CfnListenerRule(this, 'GreenCandidateHostRule', {
      listenerArn: PROD_ALB_LISTENER_ARN,
      priority: 20,
      conditions: [{ field: 'host-header', hostHeaderConfig: { values: [GREEN_CANDIDATE_HOST] } }],
      actions: [{ type: 'forward', targetGroupArn: targetGroup.targetGroupArn }],
    });
  }
}
