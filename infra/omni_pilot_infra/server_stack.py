import json

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_route53 as route53
from aws_cdk import aws_route53_targets as targets
from aws_cdk import aws_s3 as s3
from constructs import Construct

from omni_pilot_cloud import ARCHIVE_PREFIX, INDEX_KEY, MICRONUTRIENTS_SETTING, SERVER_FUNCTION_NAME

READABLE = (INDEX_KEY.split("/")[0] + "/*", ARCHIVE_PREFIX + "*")  # index/*, archive/workouts/*

# A JSON line per request. API Gateway refuses the stage without the request ID. No path, client or IP address.
ACCESS_LOG_FORMAT = json.dumps({
    "request_id": "$context.requestId",
    "time": "$context.requestTime",
    "method": "$context.httpMethod",
    "status": "$context.status",
    "latency_ms": "$context.responseLatency",
})


class OmniPilotServerStack(Stack):
    """The MCP server: one function behind an HTTP API on its own hostname.

    The bucket is only referred to by name, so this stack and the other two can be deployed on their own.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        bucket_name: str,
        code_path: str,
        hostname: str,
        parent_domain: str,
        hosted_zone_id: str,
        oauth_issuer: str,
        oauth_subject: str,
        micronutrients_switched_on: bool,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        bucket = s3.Bucket.from_bucket_name(self, "DataBucket", bucket_name)

        log_group = logs.LogGroup(
            self,
            "ServerLogs",
            log_group_name=f"/aws/lambda/{SERVER_FUNCTION_NAME}",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        function = lambda_.Function(
            self,
            "Server",
            function_name=SERVER_FUNCTION_NAME,
            runtime=lambda_.Runtime.PYTHON_3_14,
            architecture=lambda_.Architecture.ARM_64,
            handler="omni_pilot_cloud.server.handler.handler",
            code=lambda_.Code.from_asset(code_path),
            timeout=Duration.seconds(30),
            memory_size=512,
            reserved_concurrent_executions=10,
            environment={
                "BUCKET": bucket_name,
                "MCP_HOSTNAME": hostname,
                "OAUTH_ISSUER": oauth_issuer,
                "OAUTH_SUBJECT": oauth_subject,
                MICRONUTRIENTS_SETTING: "on" if micronutrients_switched_on else "off",
            },
            log_group=log_group,
        )

        # Reading only: no listing, so S3 answers 403 instead of 404 for a file that doesn't exist, and the server
        # treats a 403 like a missing file. Nothing may be written or deleted, except by CDK's basic role for the
        # function's own log.
        function.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:GetObject"], resources=[bucket.arn_for_objects(name) for name in READABLE])
        )

        zone = route53.HostedZone.from_hosted_zone_attributes(
            self, "Zone", hosted_zone_id=hosted_zone_id, zone_name=parent_domain
        )
        certificate = acm.Certificate(
            self,
            "Certificate",
            domain_name=f"*.{parent_domain}",
            validation=acm.CertificateValidation.from_dns(zone),
        )
        domain = apigw.DomainName(self, "Domain", domain_name=hostname, certificate=certificate)
        api = apigw.HttpApi(
            self, "Api", api_name=SERVER_FUNCTION_NAME, create_default_stage=False, disable_execute_api_endpoint=True
        )
        integration = integrations.HttpLambdaIntegration("ServerIntegration", function)
        api.add_routes(path="/mcp", methods=[apigw.HttpMethod.ANY], integration=integration)
        for metadata_path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            api.add_routes(
                path=metadata_path,
                methods=[apigw.HttpMethod.GET, apigw.HttpMethod.OPTIONS],
                integration=integration,
            )
        stage = apigw.HttpStage(
            self,
            "Stage",
            http_api=api,
            stage_name="$default",
            auto_deploy=True,
            throttle=apigw.ThrottleSettings(rate_limit=2, burst_limit=20),
            domain_mapping=apigw.DomainMappingOptions(domain_name=domain),
        )

        # The only place that shows requests API Gateway itself refused (429), since they never reach the function.
        access_logs = logs.LogGroup(
            self,
            "AccessLogs",
            log_group_name=f"/aws/apigateway/{SERVER_FUNCTION_NAME}",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        stage.node.default_child.access_log_settings = apigw.CfnStage.AccessLogSettingsProperty(
            destination_arn=access_logs.log_group_arn, format=ACCESS_LOG_FORMAT
        )

        route53.ARecord(
            self,
            "Address",
            zone=zone,
            record_name=hostname,
            target=route53.RecordTarget.from_alias(
                targets.ApiGatewayv2DomainProperties(domain.regional_domain_name, domain.regional_hosted_zone_id)
            ),
        )

        CfnOutput(self, "FunctionName", value=function.function_name)
        CfnOutput(self, "LogGroupName", value=log_group.log_group_name)
        CfnOutput(self, "AccessLogGroupName", value=access_logs.log_group_name)
