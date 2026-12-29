from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack, TimeZone
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_notifications as notifications
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_scheduler_targets as targets
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subscriptions
from constructs import Construct

from omni_pilot_cloud import (
    FOOD_DB_KEY,
    FUNCTION_NAME,
    GEMINI_KEY_PARAMETER,
    GEMINI_MODEL_SETTING,
    IN_PLACE,
    MAPPINGS_KEY,
    MICRONUTRIENTS_SETTING,
    TRIGGER_PREFIXES,
    USDA_KEY_PARAMETER,
)

_HOURS_WITHOUT_A_CHECK = 26  # one that is late by up to 2 hours sets off no alarm

READABLE = (
    "workouts/*", "manual/*", "macrofactor/*", "deleted/*", "archive/*", "exports/*", "index/*", *IN_PLACE,
)
# The two food files that the lookups write, never custom_foods.yaml.
WRITABLE = ("archive/*", "exports/*", "index/*", FOOD_DB_KEY, MAPPINGS_KEY)
# What a Deletion Notice erases. Never with s3:DeleteObjectVersion: the old version is the undo, for 30 days.
DELETABLE = "archive/workouts/*"


class OmniPilotIngestStack(Stack):
    """The function that archives and indexes new files and looks up new foods, what starts it, its daily check with
    the emails and an alarm for when it doesn't run, and a budget for the account.

    The bucket is only referred to by name, so this stack and the data stack can be deployed on their own.
    """

    def __init__(
        self, scope: Construct, construct_id: str, *, bucket_name: str, code_path: str, alert_email: str,
        check_switched_on: bool, micronutrients_switched_on: bool, gemini_model: str, **kwargs
    ) -> None:
        """`check_switched_on` turns on the schedule and the alarm's emails. The command works either way.

        `micronutrients_switched_on` turns on the lookups of new foods; the rights for them are there either way.
        """
        super().__init__(scope, construct_id, **kwargs)
        bucket = s3.Bucket.from_bucket_name(self, "DataBucket", bucket_name)

        log_group = logs.LogGroup(
            self,
            "IngestLogs",
            log_group_name=f"/aws/lambda/{FUNCTION_NAME}",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        # Without encryption by a key of ours, or CloudWatch couldn't publish the alarm.
        topic = sns.Topic(self, "Alerts", topic_name="omni-pilot-alerts", display_name="Omni Pilot")
        topic.add_subscription(subscriptions.EmailSubscription(alert_email))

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
            environment={
                "BUCKET": bucket_name,
                "TOPIC_ARN": topic.topic_arn,
                MICRONUTRIENTS_SETTING: "on" if micronutrients_switched_on else "off",
                GEMINI_MODEL_SETTING: gemini_model,
            },
            log_group=log_group,
        )

        # Listing also makes S3 answer 404 for a missing file instead of 403.
        function.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:ListBucket", "s3:ListBucketVersions"], resources=[bucket.bucket_arn])
        )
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

        function.add_to_role_policy(
            iam.PolicyStatement(actions=["s3:DeleteObject"], resources=[bucket.arn_for_objects(DELETABLE)])
        )

        # The keys are encrypted with SSM's default key (aws/ssm), whose policy lets SSM decrypt for this account, so
        # the role needs no KMS statement.
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameters"],
                resources=[
                    self.format_arn(service="ssm", resource="parameter", resource_name=name.lstrip("/"))
                    for name in (USDA_KEY_PARAMETER, GEMINI_KEY_PARAMETER)
                ],
            )
        )

        function.add_to_role_policy(
            iam.PolicyStatement(actions=["sns:Publish", "sns:GetTopicAttributes"], resources=[topic.topic_arn])
        )

        for prefix in TRIGGER_PREFIXES:
            bucket.add_event_notification(
                s3.EventType.OBJECT_CREATED,
                notifications.LambdaDestination(function),
                s3.NotificationKeyFilter(prefix=prefix),
            )

        scheduler.Schedule(
            self,
            "DailyCheck",
            schedule=scheduler.ScheduleExpression.cron(minute="0", hour="8", time_zone=TimeZone.EUROPE_BERLIN),
            target=targets.LambdaInvoke(
                function, input=scheduler.ScheduleTargetInput.from_object({"command": "check"}), retry_attempts=2
            ),
            enabled=check_switched_on,
        )
        self._add_alarm(log_group, topic, check_switched_on)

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

    def _add_alarm(self, log_group: logs.LogGroup, topic: sns.Topic, switched_on: bool) -> None:
        """An email from AWS itself when no check has finished for 26 hours, whether it failed or never ran."""
        finished = logs.MetricFilter(
            self,
            "FinishedChecks",
            log_group=log_group,
            metric_namespace="OmniPilot",
            metric_name="FinishedIngestChecks",
            metric_value="1",  # and no value for other lines: an hour without a check is missing data
            filter_pattern=logs.FilterPattern.all(
                logs.FilterPattern.string_value("$.job", "=", "check"),
                logs.FilterPattern.string_value("$.outcome", "=", "finished"),
            ),
        )
        alarm = cloudwatch.Alarm(
            self,
            "NoCheckFinished",
            alarm_name="omni-pilot-ingest-check",
            alarm_description=f"No Ingest Check has finished for {_HOURS_WITHOUT_A_CHECK} hours. "
                              "See the log of the function omni-pilot-ingest, or run `make ingest-check`.",
            metric=finished.metric(statistic="Sum", period=Duration.hours(1)),
            evaluation_periods=_HOURS_WITHOUT_A_CHECK,
            datapoints_to_alarm=_HOURS_WITHOUT_A_CHECK,
            threshold=1,
            comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.BREACHING,
            actions_enabled=switched_on,
        )
        alarm.add_alarm_action(cloudwatch_actions.SnsAction(topic))
