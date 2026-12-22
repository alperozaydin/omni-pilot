"""PROTOTYPE, throwaway: HTTP API + custom domain + one Lambda. Hostname and zone come from .env.local."""

import os
from pathlib import Path

from aws_cdk import App, CfnOutput, Duration, Environment, RemovalPolicy, Stack, Tags
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_route53 as route53
from aws_cdk import aws_route53_targets as targets

HOST = os.environ["PROTO_MCP_HOST"]
ZONE_NAME = os.environ["PROTO_MCP_ZONE_NAME"]
ZONE_ID = os.environ["PROTO_MCP_ZONE_ID"]
MEMORY_MB = int(os.environ.get("PROTO_MCP_MEMORY_MB", "512"))
TOKEN_PATH = "/omni-pilot-mcp-prototype/tokens"

app = App()
stack = Stack(
    app,
    "OmniPilotMcpPrototype",
    env=Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"), region="eu-central-1"),
    description="PROTOTYPE - safe to delete (cdk destroy)",
)
Tags.of(stack).add("purpose", "throwaway-prototype")

function = lambda_.Function(
    stack,
    "ServerV2",  # renamed once, to test replacing the function behind the domain
    runtime=lambda_.Runtime.PYTHON_3_14,
    architecture=lambda_.Architecture.ARM_64,
    handler="handler.handler",
    code=lambda_.Code.from_asset(str(Path(__file__).parent / "build")),
    memory_size=MEMORY_MB,
    timeout=Duration.seconds(30),
    reserved_concurrent_executions=10,
    environment={"MCP_HOST": HOST, "TOKEN_PATH": TOKEN_PATH},
    log_group=logs.LogGroup(
        stack, "ServerLogs", retention=logs.RetentionDays.ONE_WEEK, removal_policy=RemovalPolicy.DESTROY
    ),
)
function.add_to_role_policy(
    iam.PolicyStatement(
        actions=["ssm:GetParametersByPath"],
        resources=[stack.format_arn(service="ssm", resource="parameter", resource_name=TOKEN_PATH.lstrip("/"))],
    )
)

zone = route53.HostedZone.from_hosted_zone_attributes(stack, "Zone", hosted_zone_id=ZONE_ID, zone_name=ZONE_NAME)
certificate = acm.Certificate(
    stack, "Certificate", domain_name=f"*.{ZONE_NAME}", validation=acm.CertificateValidation.from_dns(zone)
)
domain = apigw.DomainName(stack, "Domain", domain_name=HOST, certificate=certificate)
api = apigw.HttpApi(stack, "Api", create_default_stage=False, disable_execute_api_endpoint=True)
api.add_routes(
    path="/mcp",
    methods=[apigw.HttpMethod.ANY],
    integration=integrations.HttpLambdaIntegration("ServerIntegration", function),
)
stage = apigw.HttpStage(
    stack,
    "Stage",
    http_api=api,
    stage_name="$default",
    auto_deploy=True,
    throttle=apigw.ThrottleSettings(rate_limit=2, burst_limit=20),
    domain_mapping=apigw.DomainMappingOptions(domain_name=domain),
)

# The access log is the only place that shows requests the throttle refused (429). It holds no IP addresses.
access_logs = logs.LogGroup(
    stack, "AccessLogs", retention=logs.RetentionDays.ONE_WEEK, removal_policy=RemovalPolicy.DESTROY
)
stage.node.default_child.access_log_settings = apigw.CfnStage.AccessLogSettingsProperty(
    destination_arn=access_logs.log_group_arn,
    format=(
        '{"request_id":"$context.requestId","time":"$context.requestTime","method":"$context.httpMethod","path":"$context.path",'
        '"status":"$context.status","latency_ms":"$context.responseLatency",'
        '"integration_ms":"$context.integrationLatency","error":"$context.error.message",'
        '"user_agent":"$context.identity.userAgent"}'
    ),
)

route53.ARecord(
    stack,
    "Address",
    zone=zone,
    record_name=HOST,
    target=route53.RecordTarget.from_alias(
        targets.ApiGatewayv2DomainProperties(domain.regional_domain_name, domain.regional_hosted_zone_id)
    ),
)
CfnOutput(stack, "FunctionName", value=function.function_name)
CfnOutput(stack, "ServerLogGroup", value=function.log_group.log_group_name)
CfnOutput(stack, "AccessLogGroup", value=access_logs.log_group_name)
app.synth()
