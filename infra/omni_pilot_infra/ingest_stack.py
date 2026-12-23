from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_notifications as notifications
from constructs import Construct

from omni_pilot_cloud import FUNCTION_NAME, TRIGGER_PREFIXES

READABLE = (
    "workouts/*", "manual/*", "macrofactor/*", "archive/*", "exports/*", "index/*", "exercise_aliases.yaml",
)
WRITABLE = ("archive/*", "exports/*", "index/*")


class OmniPilotIngestStack(Stack):
    """The function that archives and indexes new files, what starts it, and a budget for the account.

    The bucket is only referred to by name, so this stack and the data stack can be deployed on their own.
    """

    def __init__(
        self, scope: Construct, construct_id: str, *, bucket_name: str, code_path: str, alert_email: str, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        bucket = s3.Bucket.from_bucket_name(self, "DataBucket", bucket_name)

        log_group = logs.LogGroup(
            self,
            "IngestLogs",
            log_group_name=f"/aws/lambda/{FUNCTION_NAME}",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        function = lambda_.Function(
            self,
            "Ingest",
            function_name=FUNCTION_NAME,
            runtime=lambda_.Runtime.PYTHON_3_14,
            architecture=lambda_.Architecture.ARM_64,
            handler="omni_pilot_cloud.handler.handler",
            code=lambda_.Code.from_asset(code_path),
            timeout=Duration.minutes(15),
            memory_size=512,
            reserved_concurrent_executions=1,
            environment={"BUCKET": bucket_name},
            log_group=log_group,
        )

        # Listing also makes S3 answer 404 for a missing file instead of 403. Nothing may be deleted.
        function.add_to_role_policy(iam.PolicyStatement(actions=["s3:ListBucket"], resources=[bucket.bucket_arn]))
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject", "s3:GetObjectVersion"],
                resources=[bucket.arn_for_objects(name) for name in READABLE],
            )
        )
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject"], resources=[bucket.arn_for_objects(name) for name in WRITABLE]
            )
        )

        for prefix in TRIGGER_PREFIXES:
            bucket.add_event_notification(
                s3.EventType.OBJECT_CREATED,
                notifications.LambdaDestination(function),
                s3.NotificationKeyFilter(prefix=prefix),
            )

        budgets.CfnBudget(
            self,
            "MonthlyBudget",
            budget=budgets.CfnBudget.BudgetDataProperty(
                budget_type="COST",
                time_unit="MONTHLY",
                budget_limit=budgets.CfnBudget.SpendProperty(amount=5, unit="USD"),
            ),
            notifications_with_subscribers=[
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        notification_type=kind,
                        comparison_operator="GREATER_THAN",
                        threshold=dollars,
                        threshold_type="ABSOLUTE_VALUE",
                    ),
                    subscribers=[budgets.CfnBudget.SubscriberProperty(subscription_type="EMAIL", address=alert_email)],
                )
                for kind, dollars in (("ACTUAL", 3), ("ACTUAL", 5), ("FORECASTED", 5))
            ],
        )

        CfnOutput(self, "FunctionName", value=function.function_name)
        CfnOutput(self, "LogGroupName", value=log_group.log_group_name)
