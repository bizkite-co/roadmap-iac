import assert = require('node:assert/strict');
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import vm = require('node:vm');
import * as cdk from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { ProdCloudFrontStack } from '../lib/prod-cloudfront-stack';

const app = new cdk.App();
const stack = new ProdCloudFrontStack(app, 'ProdCloudFrontStackTest', {
  env: { account: '865664998993', region: 'us-east-1' },
});
const template = Template.fromStack(stack).toJSON();
const distributions = Object.values(template.Resources).filter(
  (resource: any) => resource.Type === 'AWS::CloudFront::Distribution',
) as any[];
assert.equal(distributions.length, 1, 'synthesis should contain exactly one PROD distribution');

const distribution = distributions[0].Properties.DistributionConfig;
assert.deepEqual(
  distribution.Aliases,
  ['roadmappartners.net', 'www.roadmappartners.net', 'green-candidate.roadmappartners.net'],
);

const securityHeadersPolicies = Object.values(template.Resources).filter(
  (resource: any) => resource.Type === 'AWS::CloudFront::ResponseHeadersPolicy',
) as any[];
assert.equal(securityHeadersPolicies.length, 1, 'synthesis should contain the managed PROD security headers policy');
const csp = securityHeadersPolicies[0].Properties.ResponseHeadersPolicyConfig.SecurityHeadersConfig
  .ContentSecurityPolicy.ContentSecurityPolicy as string;
assert.match(csp, /form-action 'self' https:\/\/secure\.authorize\.net https:\/\/test\.authorize\.net/);
assert.equal(distribution.DefaultCacheBehavior.ResponseHeadersPolicyId.Ref,
  Object.keys(template.Resources).find(
    (logicalId) => template.Resources[logicalId].Type === 'AWS::CloudFront::ResponseHeadersPolicy',
  ));

const functions = Object.values(template.Resources).filter(
  (resource: any) => resource.Type === 'AWS::CloudFront::Function',
) as any[];
assert.equal(functions.length, 1, 'synthesis should contain the canonical redirect function');
const functionLogicalId = Object.keys(template.Resources).find(
  (logicalId) => template.Resources[logicalId].Type === 'AWS::CloudFront::Function',
);
assert.equal(distribution.DefaultCacheBehavior.FunctionAssociations.length, 1);
assert.deepEqual(distribution.DefaultCacheBehavior.FunctionAssociations[0], {
  EventType: 'viewer-request',
  FunctionARN: { 'Fn::GetAtt': [functionLogicalId, 'FunctionARN'] },
});
const redirectCode = functions[0].Properties.FunctionCode as string;
assert.match(redirectCode, /www\.roadmappartners\.net/);
assert.match(redirectCode, /https:\/\/roadmappartners\.net/);
assert.match(redirectCode, /request\.uri/);
assert.match(redirectCode, /request\.querystring/);

const redirectEvent = {
  request: {
    headers: { host: { value: 'www.roadmappartners.net' } },
    uri: '/roadmap/login.html',
    querystring: { source: { value: 'campaign%20link' } },
  },
};
const redirectResponse = vm.runInNewContext(`${redirectCode}\nhandler(event)`, { event: redirectEvent });
assert.equal(redirectResponse.statusCode, 301);
assert.equal(
  redirectResponse.headers.location.value,
  'https://roadmappartners.net/roadmap/login.html?source=campaign%20link',
);

const canonicalEvent = {
  request: {
    headers: { host: { value: 'roadmappartners.net' } },
    uri: '/roadmap/login.html',
    querystring: {},
  },
};
const canonicalResponse = vm.runInNewContext(`${redirectCode}\nhandler(event)`, { event: canonicalEvent });
assert.equal(canonicalResponse, canonicalEvent.request, 'canonical host must continue to the application');

const executionRole = JSON.parse(readFileSync(join(__dirname, '../templates/prod-cloudfront-execution-role.json'), 'utf8'));
const roleStatements = executionRole.Resources.ProdCloudFrontExecutionRole.Properties.Policies[0]
  .PolicyDocument.Statement;
const createFunctionStatement = roleStatements.find((statement: any) =>
  statement.Action.includes('cloudfront:CreateFunction'),
);
assert.deepEqual(createFunctionStatement.Action.sort(), ['cloudfront:CreateFunction', 'cloudfront:ListFunctions']);
assert.equal(createFunctionStatement.Resource, '*');
const manageFunctionStatement = roleStatements.find((statement: any) =>
  statement.Action.includes('cloudfront:UpdateFunction'),
);
assert.equal(
  manageFunctionStatement.Resource,
  'arn:aws:cloudfront::865664998993:function/roadmap-www-canonical-redirect',
);
for (const action of ['DeleteFunction', 'DescribeFunction', 'GetFunction', 'ListTagsForResource', 'PublishFunction', 'TagResource', 'UntagResource']) {
  assert.ok(manageFunctionStatement.Action.includes(`cloudfront:${action}`), `role should allow ${action}`);
}

console.log('PROD CloudFront www alias and canonical redirect synthesis passed.');
