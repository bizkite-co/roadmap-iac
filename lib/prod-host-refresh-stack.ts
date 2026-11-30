import { Stack, StackProps, Duration } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as scheduler from 'aws-cdk-lib/aws-scheduler';

/**
 * Weekly PROD EC2 stop/start so AWS can place the host on refreshed hardware.
 * Resolve the instance from RoadmapRole at invocation time; a blue/green swap
 * must not leave this maintenance schedule attached to the former PROD host.
 */
export class ProdHostRefreshStack extends Stack {
  constructor(scope: Construct, id: string, props?: StackProps) {
    super(scope, id, props);

    const ebsKeyArn = `arn:aws:kms:${this.region}:${this.account}:key/eb82ffaf-3981-479f-9b08-7b33ebb0b450`;
    const refreshRole = new iam.Role(this, 'RefreshFunctionRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'Find and refresh only the EC2 instance currently tagged PROD-ACTIVE.',
      managedPolicies: [iam.ManagedPolicy.fromAwsManagedPolicyName('service-role/AWSLambdaBasicExecutionRole')],
    });
    refreshRole.addToPolicy(new iam.PolicyStatement({
      actions: ['ec2:DescribeInstances'],
      resources: ['*'],
    }));
    refreshRole.addToPolicy(new iam.PolicyStatement({
      actions: ['ec2:StopInstances', 'ec2:StartInstances'],
      resources: [`arn:aws:ec2:${this.region}:${this.account}:instance/*`],
      conditions: { StringEquals: { 'ec2:ResourceTag/RoadmapRole': 'PROD-ACTIVE' } },
    }));
    refreshRole.addToPolicy(new iam.PolicyStatement({
      actions: [
        'kms:Decrypt',
        'kms:DescribeKey',
        'kms:GenerateDataKeyWithoutPlaintext',
        'kms:ReEncrypt*',
      ],
      resources: [ebsKeyArn],
    }));
    refreshRole.addToPolicy(new iam.PolicyStatement({
      actions: ['kms:CreateGrant'],
      resources: [ebsKeyArn],
      conditions: { Bool: { 'kms:GrantIsForAWSResource': true } },
    }));

    const refreshFunction = new lambda.Function(this, 'RefreshActiveProdHost', {
      runtime: lambda.Runtime.PYTHON_3_12,
      handler: 'index.main',
      timeout: Duration.minutes(10),
      role: refreshRole,
      environment: { TARGET_ROLE_TAG: 'PROD-ACTIVE' },
      code: lambda.Code.fromInline(`
import boto3
import os

ec2 = boto3.client('ec2')

def find_target(state):
    response = ec2.describe_instances(Filters=[
        {'Name': 'tag:RoadmapRole', 'Values': [os.environ['TARGET_ROLE_TAG']]},
        {'Name': 'instance-state-name', 'Values': [state]},
    ])
    matches = [instance for reservation in response['Reservations']
               for instance in reservation['Instances']]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one {os.environ['TARGET_ROLE_TAG']} instance in {state}; found {len(matches)}")
    return matches[0]

def main(event, context):
    action = event.get('Action')
    if action == 'stop':
        instance = find_target('running')
        instance_id = instance['InstanceId']
        ec2.stop_instances(InstanceIds=[instance_id])
        ec2.get_waiter('instance_stopped').wait(InstanceIds=[instance_id], WaiterConfig={'Delay': 5, 'MaxAttempts': 90})
    elif action == 'start':
        instance = find_target('stopped')
        instance_id = instance['InstanceId']
        ec2.start_instances(InstanceIds=[instance_id])
        ec2.get_waiter('instance_running').wait(InstanceIds=[instance_id], WaiterConfig={'Delay': 5, 'MaxAttempts': 90})
    else:
        raise ValueError(f'Unsupported refresh action: {action!r}')
    print(f"Completed PROD active host {action}: {instance_id}")
    return {'instance_id': instance_id, 'action': action}
      `),
    });

    const schedulerRole = new iam.Role(this, 'SchedulerRole', {
      assumedBy: new iam.ServicePrincipal('scheduler.amazonaws.com'),
      description: 'Invoke the PROD active-host refresh Lambda on the weekly maintenance schedule.',
    });
    schedulerRole.addToPolicy(new iam.PolicyStatement({
      actions: ['lambda:InvokeFunction'],
      resources: [refreshFunction.functionArn],
    }));

    const target = (action: 'stop' | 'start'): scheduler.CfnSchedule.TargetProperty => ({
      arn: refreshFunction.functionArn,
      roleArn: schedulerRole.roleArn,
      input: JSON.stringify({ Action: action }),
    });

    new scheduler.CfnSchedule(this, 'WeeklyStop', {
      name: 'roadmap-prod-weekly-stop',
      description: 'Stop the current RoadmapRole=PROD-ACTIVE host Saturday 04:00 America/Los_Angeles.',
      scheduleExpression: 'cron(0 4 ? * SAT *)',
      scheduleExpressionTimezone: 'America/Los_Angeles',
      flexibleTimeWindow: { mode: 'OFF' },
      target: target('stop'),
    });

    new scheduler.CfnSchedule(this, 'WeeklyStart', {
      name: 'roadmap-prod-weekly-start',
      description: 'Start the stopped RoadmapRole=PROD-ACTIVE host Saturday 04:10 America/Los_Angeles.',
      scheduleExpression: 'cron(10 4 ? * SAT *)',
      scheduleExpressionTimezone: 'America/Los_Angeles',
      flexibleTimeWindow: { mode: 'OFF' },
      target: target('start'),
    });
  }
}
