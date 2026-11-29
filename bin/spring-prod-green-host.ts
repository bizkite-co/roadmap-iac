#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib';
import { SpringProdGreenHostStack } from '../lib/spring-prod-green-host-stack';

const app = new cdk.App();
const account = process.env.AWS_ACCOUNT_ID;
const amiId = process.env.SPRING_PROD_GREEN_AMI_ID;
if (account !== '865664998993') {
  throw new Error(`Refusing PROD green stack: expected account 865664998993, got ${account ?? 'unset'}.`);
}
if (!amiId || !/^ami-[0-9a-f]+$/.test(amiId)) {
  throw new Error('SPRING_PROD_GREEN_AMI_ID must be a PROD-owned AMI ID.');
}
new SpringProdGreenHostStack(app, 'RoadmapSpringProdGreenHostStack', {
  env: { account, region: process.env.AWS_REGION ?? 'us-west-1' },
  amiId,
  enableProductionIntegrations: process.env.SPRING_PROD_GREEN_ENABLE_PROD_PERMISSIONS === 'true',
});
