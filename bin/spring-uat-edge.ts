#!/usr/bin/env node
import * as fs from 'fs';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import { SpringUatEdgeStack } from '../lib/spring-uat-edge-stack';

const app = new cdk.App();
const configPath = path.join(process.cwd(), 'spring-uat-edge.config.json');
const config = JSON.parse(fs.readFileSync(configPath, 'utf8')) as {
  accountId: string;
  region: string;
  hostInstanceId: string;
  hostSecurityGroupId: string;
  originCertificateArn: string;
  viewerCertificateArn: string;
  wildcardViewerCertificateArn: string;
  cloudFrontOriginFacingPrefixListId: string;
};
const account = process.env.AWS_ACCOUNT_ID;
if (account !== config.accountId) {
  throw new Error(`Refusing UAT edge stack: AWS_ACCOUNT_ID is ${account ?? 'unset'}, expected ${config.accountId}.`);
}

new SpringUatEdgeStack(app, 'RoadmapSpringUatEdgeStack', {
  env: { account, region: config.region },
  hostInstanceId: config.hostInstanceId,
  hostSecurityGroupId: config.hostSecurityGroupId,
  originCertificateArn: config.originCertificateArn,
  viewerCertificateArn: config.viewerCertificateArn,
  wildcardViewerCertificateArn: config.wildcardViewerCertificateArn,
  cloudFrontOriginFacingPrefixListId: config.cloudFrontOriginFacingPrefixListId,
});
