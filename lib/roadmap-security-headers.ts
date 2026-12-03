import { Duration } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';

// The default AWS SecurityHeadersPolicy omits CSP. Keep the policy in IaC so
// rebuilding a CloudFront distribution cannot silently drop this header.
export const ROADMAP_CONTENT_SECURITY_POLICY = [
  "default-src 'self'",
  "script-src 'self' 'unsafe-inline' https://code.jquery.com https://www.googletagmanager.com https://www.google-analytics.com https://ssl.google-analytics.com https://www.clarity.ms https://*.clarity.ms https://challenges.cloudflare.com",
  "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://stackpath.bootstrapcdn.com https://use.fontawesome.com https://netdna.bootstrapcdn.com https://code.jquery.com",
  "font-src 'self' data: https://fonts.gstatic.com https://use.fontawesome.com https://netdna.bootstrapcdn.com https://stackpath.bootstrapcdn.com",
  "img-src 'self' data: https:",
  'frame-src https://www.googletagmanager.com https://player.vimeo.com https://challenges.cloudflare.com',
  "connect-src 'self' https://www.google-analytics.com https://www.googletagmanager.com https://stats.g.doubleclick.net https://api.w.org https://*.clarity.ms https://stackpath.bootstrapcdn.com",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self' https://secure.authorize.net https://test.authorize.net",
].join('; ');

export function createRoadmapSecurityHeadersPolicy(
  scope: Construct,
  id: string,
  policyName: string,
): cloudfront.ResponseHeadersPolicy {
  return new cloudfront.ResponseHeadersPolicy(scope, id, {
    responseHeadersPolicyName: policyName,
    comment: 'Roadmap browser security headers, including the validated CSP allowlist.',
    securityHeadersBehavior: {
      contentSecurityPolicy: {
        contentSecurityPolicy: ROADMAP_CONTENT_SECURITY_POLICY,
        override: true,
      },
      contentTypeOptions: { override: true },
      frameOptions: { frameOption: cloudfront.HeadersFrameOption.DENY, override: true },
      referrerPolicy: {
        referrerPolicy: cloudfront.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN,
        override: true,
      },
      strictTransportSecurity: {
        accessControlMaxAge: Duration.days(365),
        includeSubdomains: true,
        override: true,
      },
      xssProtection: { protection: true, modeBlock: true, override: true },
    },
  });
}
