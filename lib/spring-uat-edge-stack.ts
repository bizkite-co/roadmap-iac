import { CfnOutput, Duration, Stack, StackProps } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as elbv2 from 'aws-cdk-lib/aws-elasticloadbalancingv2';
import * as targets from 'aws-cdk-lib/aws-elasticloadbalancingv2-targets';
import { createRoadmapSecurityHeadersPolicy } from './roadmap-security-headers';

export interface SpringUatEdgeStackProps extends StackProps {
  hostInstanceId: string;
  hostSecurityGroupId: string;
  originCertificateArn: string;
  viewerCertificateArn: string;
  wildcardViewerCertificateArn: string;
  cloudFrontOriginFacingPrefixListId: string;
}

/** Public UAT ingress. All compute and edge resources are deployed in the UAT account. */
export class SpringUatEdgeStack extends Stack {
  constructor(scope: Construct, id: string, props: SpringUatEdgeStackProps) {
    super(scope, id, props);

    const region = props.env?.region ?? process.env.AWS_REGION ?? 'us-west-1';
    if (region !== 'us-west-1') {
      throw new Error(`Spring UAT origin must be deployed in us-west-1, got ${region}.`);
    }

    const vpc = ec2.Vpc.fromLookup(this, 'UatVpc', { isDefault: true });
    const albSecurityGroup = new ec2.SecurityGroup(this, 'UatAlbSecurityGroup', {
      vpc,
      description: 'HTTPS ingress from CloudFront origin-facing addresses only.',
      allowAllOutbound: true,
    });
    const cloudFrontOriginFacing = ec2.Peer.prefixList(props.cloudFrontOriginFacingPrefixListId);
    albSecurityGroup.addIngressRule(cloudFrontOriginFacing, ec2.Port.tcp(443), 'CloudFront HTTPS origin traffic');

    const hostSecurityGroup = ec2.SecurityGroup.fromSecurityGroupId(
      this,
      'UatHostSecurityGroup',
      props.hostSecurityGroupId,
      { mutable: false },
    );
    new ec2.CfnSecurityGroupIngress(this, 'AllowUatAlbToHostHttp', {
      groupId: hostSecurityGroup.securityGroupId,
      ipProtocol: 'tcp',
      fromPort: 80,
      toPort: 80,
      sourceSecurityGroupId: albSecurityGroup.securityGroupId,
      description: 'Allow the UAT ALB to reach Apache on the Spring host.',
    });

    const targetGroup = new elbv2.ApplicationTargetGroup(this, 'SpringUatTargets', {
      vpc,
      targetType: elbv2.TargetType.INSTANCE,
      protocol: elbv2.ApplicationProtocol.HTTP,
      port: 80,
      targets: [new targets.InstanceIdTarget(props.hostInstanceId, 80)],
      healthCheck: {
        path: '/roadmap/login.html',
        healthyHttpCodes: '200-399',
        interval: Duration.seconds(20),
        timeout: Duration.seconds(5),
        healthyThresholdCount: 2,
        unhealthyThresholdCount: 3,
      },
    });

    const alb = new elbv2.ApplicationLoadBalancer(this, 'SpringUatAlb', {
      vpc,
      internetFacing: true,
      securityGroup: albSecurityGroup,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
      idleTimeout: Duration.seconds(120),
    });
    alb.addListener('HttpsListener', {
      port: 443,
      open: false,
      certificates: [elbv2.ListenerCertificate.fromArn(props.originCertificateArn)],
      protocol: elbv2.ApplicationProtocol.HTTPS,
      defaultTargetGroups: [targetGroup],
    });
    const aliasMode = this.node.tryGetContext('aliasMode') ?? 'none';
    if (!['none', 'wildcard', 'uat'].includes(aliasMode)) {
      throw new Error(`Unsupported Spring UAT alias mode: ${aliasMode}.`);
    }
    const viewerCertificateArn = aliasMode === 'wildcard'
      ? props.wildcardViewerCertificateArn
      : props.viewerCertificateArn;
    const viewerCertificate = aliasMode !== 'none'
      ? acm.Certificate.fromCertificateArn(this, 'UatViewerCertificate', viewerCertificateArn)
      : undefined;
    const securityHeaders = createRoadmapSecurityHeadersPolicy(
      this,
      'RoadmapSecurityHeaders',
      'RoadmapSpringUatSecurityHeadersWithCsp',
    );
    const distribution = new cloudfront.Distribution(this, 'SpringUatDistribution', {
      comment: 'Spring UAT front door in the dedicated UAT AWS account.',
      domainNames: aliasMode === 'wildcard'
        ? ['*.roadmappartners.net']
        : aliasMode === 'uat' ? ['uat.roadmappartners.net'] : undefined,
      defaultBehavior: {
        origin: new origins.HttpOrigin('uat-origin.roadmappartners.net', {
          protocolPolicy: cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
          readTimeout: Duration.seconds(60),
        }),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
        cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
        originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER,
        responseHeadersPolicy: securityHeaders,
        compress: true,
      },
      certificate: viewerCertificate,
      minimumProtocolVersion: cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
      priceClass: cloudfront.PriceClass.PRICE_CLASS_100,
      enableIpv6: true,
    });

    new CfnOutput(this, 'SpringUatAlbDnsName', { value: alb.loadBalancerDnsName });
    new CfnOutput(this, 'SpringUatDistributionId', { value: distribution.distributionId });
    new CfnOutput(this, 'SpringUatDistributionDomainName', { value: distribution.distributionDomainName });
  }
}
