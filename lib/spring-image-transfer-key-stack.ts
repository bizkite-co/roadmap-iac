import { Duration, RemovalPolicy, Stack, StackProps, CfnOutput } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';

const UAT_ACCOUNT = '678086717998';
const PROD_ACCOUNT = '865664998993';

/** Temporary least-privilege key used only to copy the sanitized Spring AMI. */
export class SpringImageTransferKeyStack extends Stack {
  constructor(scope: Construct, id: string, props?: StackProps) {
    super(scope, id, props);
    if (this.account !== UAT_ACCOUNT) {
      throw new Error(`Image transfer key may only be deployed in UAT (${UAT_ACCOUNT}); got ${this.account}.`);
    }

    const key = new kms.Key(this, 'SanitizedImageTransferKey', {
      alias: 'alias/roadmap-spring-prod-image-transfer',
      description: 'Temporary cross-account re-encryption key for sanitized Spring cutover AMIs.',
      enableKeyRotation: true,
      removalPolicy: RemovalPolicy.DESTROY,
      pendingWindow: Duration.days(7),
    });

    key.addToResourcePolicy(new iam.PolicyStatement({
      sid: 'AllowProdAccountToReencryptSharedSanitizedImageSnapshots',
      principals: [new iam.AccountPrincipal(PROD_ACCOUNT)],
      actions: [
        'kms:Decrypt',
        'kms:DescribeKey',
        'kms:ReEncryptFrom',
        'kms:CreateGrant',
      ],
      resources: ['*'],
    }));

    new CfnOutput(this, 'TransferKeyArn', { value: key.keyArn });
    new CfnOutput(this, 'TransferKeyAlias', { value: 'alias/roadmap-spring-prod-image-transfer' });
  }
}
