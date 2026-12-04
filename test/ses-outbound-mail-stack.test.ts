import assert = require('node:assert/strict');
import * as cdk from 'aws-cdk-lib';
import { SesOutboundMailStack } from '../lib/ses-outbound-mail-stack';

const app = new cdk.App();
const stack = new SesOutboundMailStack(app, 'SesOutboundMailStackTest', {
  env: { account: '865664998993', region: 'us-west-1' },
});
const template = cdk.assertions.Template.fromStack(stack).toJSON();
const resources = Object.values(template.Resources) as any[];

const functions = resources.filter((resource) => resource.Type === 'AWS::Lambda::Function');
assert.equal(functions.length, 1, 'the SES event consumer should be a single Lambda');
assert.equal(functions[0].Properties.Runtime, 'python3.12');
assert.equal(functions[0].Properties.Handler, 'ses_email_event_logger.handler');

const logGroups = resources.filter((resource) => resource.Type === 'AWS::Logs::LogGroup');
assert.equal(logGroups.length, 1, 'the SES event consumer should have a dedicated log group');
assert.equal(logGroups[0].Properties.LogGroupName, '/roadmap/prod/ses-email-events');
assert.equal(logGroups[0].Properties.RetentionInDays, 90);

const subscriptions = resources.filter((resource) => resource.Type === 'AWS::SNS::Subscription');
assert.equal(subscriptions.length, 1, 'the SES notifications topic should be consumed');
assert.equal(subscriptions[0].Properties.Protocol, 'lambda');
assert.equal(
  subscriptions[0].Properties.TopicArn,
  'arn:aws:sns:us-west-1:865664998993:ses-email-events',
);

console.log('SES password-reset delivery logging synthesis passed.');
