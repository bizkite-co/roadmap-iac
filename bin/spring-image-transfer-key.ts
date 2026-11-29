#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib';
import { SpringImageTransferKeyStack } from '../lib/spring-image-transfer-key-stack';

const app = new cdk.App();
const account = process.env.AWS_ACCOUNT_ID;
if (account !== '678086717998') {
  throw new Error(`Refusing image-transfer key stack: expected UAT account 678086717998, got ${account ?? 'unset'}.`);
}
new SpringImageTransferKeyStack(app, 'RoadmapSpringImageTransferKeyStack', {
  env: { account, region: process.env.AWS_REGION ?? 'us-west-1' },
});
