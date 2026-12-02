import { Stack, StackProps, CfnOutput, Duration, Tags } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as route53 from 'aws-cdk-lib/aws-route53';
import * as route53Targets from 'aws-cdk-lib/aws-route53-targets';
import { createRoadmapSecurityHeadersPolicy } from './roadmap-security-headers';

const PROD_DNS_ZONE_ID = 'Z04879222BU448TUVC86H';
const PROD_WAF_WEB_ACL_ARN = 'arn:aws:wafv2:us-east-1:865664998993:global/webacl/roadmap-prod-web-acl/a984a507-f420-442b-937b-a0459c1983ee';

export class ProdCloudFrontStack extends Stack {
  constructor(scope: Construct, id: string, props?: StackProps) {
    super(scope, id, props);

    const certificate = acm.Certificate.fromCertificateArn(
      this,
      'RoadmapPartnersWildcardCertificate',
      'arn:aws:acm:us-east-1:865664998993:certificate/a3c6ca37-90df-4d09-aecb-183a06dc0650'
    );
    const securityHeaders = createRoadmapSecurityHeadersPolicy(
      this,
      'RoadmapSecurityHeaders',
      'RoadmapProdSecurityHeadersWithCsp',
    );
    const wwwCanonicalRedirect = new cloudfront.Function(this, 'RoadmapWwwCanonicalRedirect', {
      functionName: 'roadmap-www-canonical-redirect',
      comment: 'Redirect www.roadmappartners.net to the canonical Roadmap hostname.',
      runtime: cloudfront.FunctionRuntime.JS_2_0,
      code: cloudfront.FunctionCode.fromInline(`function handler(event) {
  var request = event.request;
  var host = request.headers.host && request.headers.host.value.toLowerCase();
  if (host !== 'www.roadmappartners.net') {
    return request;
  }

  var queryParts = [];
  var querystring = request.querystring || {};
  Object.keys(querystring).forEach(function (name) {
    var parameter = querystring[name];
    if (parameter.multiValue) {
      parameter.multiValue.forEach(function (value) {
        queryParts.push(name + '=' + value.value);
      });
    } else if (parameter.value !== undefined) {
      queryParts.push(name + '=' + parameter.value);
    } else {
      queryParts.push(name);
    }
  });

  var location = 'https://roadmappartners.net' + request.uri;
  if (queryParts.length) {
    location += '?' + queryParts.join('&');
  }
  return {
    statusCode: 301,
    statusDescription: 'Moved Permanently',
    headers: {
      location: { value: location },
      'cache-control': { value: 'max-age=3600' }
    }
  };
}`),
    });

    const distribution = new cloudfront.Distribution(this, 'ProdDistribution', {
      comment: 'roadmappartners.net - PROD CloudFront front door for ACM migration',
      defaultBehavior: {
        // Public traffic terminates on the production ALB. Deploying this
        // stack must keep that origin. The ALB and its us-west-1 certificate
        // were created outside this stack; do not point this origin back at
        // the EC2 public DNS.
        origin: new origins.HttpOrigin('roadmap-prod-origin-1785733092.us-west-1.elb.amazonaws.com', {
          protocolPolicy: cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
          readTimeout: Duration.seconds(30),
          keepaliveTimeout: Duration.seconds(5),
        }),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
        cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
        originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER,
        responseHeadersPolicy: securityHeaders,
        functionAssociations: [{
          function: wwwCanonicalRedirect,
          eventType: cloudfront.FunctionEventType.VIEWER_REQUEST,
        }],
        compress: true,
      },
      domainNames: ['roadmappartners.net', 'www.roadmappartners.net', 'green-candidate.roadmappartners.net'],
      certificate,
      webAclId: PROD_WAF_WEB_ACL_ARN,
      minimumProtocolVersion: cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
      priceClass: cloudfront.PriceClass.PRICE_CLASS_100,
      enableIpv6: true,
    });
    Tags.of(distribution).add('ManagedBy', 'roadmap-iac');

    new CfnOutput(this, 'ProdDistributionId', {
      value: distribution.distributionId,
    });

    new CfnOutput(this, 'ProdDistributionDomainName', {
      value: distribution.distributionDomainName,
    });
    new CfnOutput(this, 'RoadmapSecurityHeadersPolicyId', {
      value: securityHeaders.responseHeadersPolicyId,
    });

    const zone = route53.HostedZone.fromHostedZoneAttributes(this, 'RoadmapPartnersPublicZone', {
      hostedZoneId: PROD_DNS_ZONE_ID,
      zoneName: 'roadmappartners.net',
    });
    new route53.ARecord(this, 'GreenCandidateCloudFrontAlias', {
      zone,
      recordName: 'green-candidate',
      target: route53.RecordTarget.fromAlias(new route53Targets.CloudFrontTarget(distribution)),
    });
  }
}
