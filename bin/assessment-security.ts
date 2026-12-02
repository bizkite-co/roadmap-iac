#!/usr/bin/env node
import 'source-map-support/register';
import * as cdk from 'aws-cdk-lib';
import {
  RoadmapDnssecStack,
  RoadmapGuardDutyEastStack,
  RoadmapGuardDutyWestStack,
} from '../lib/assessment-security-stack';

const app = new cdk.App();
const account = '865664998993';

new RoadmapDnssecStack(app, 'RoadmapDnssecStack', {
  env: { account, region: 'us-east-1' },
});

new RoadmapGuardDutyWestStack(app, 'RoadmapGuardDutyWestStack', {
  env: { account, region: 'us-west-1' },
});

new RoadmapGuardDutyEastStack(app, 'RoadmapGuardDutyEastStack', {
  env: { account, region: 'us-east-1' },
});
