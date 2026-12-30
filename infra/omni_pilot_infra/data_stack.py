from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from constructs import Construct

from omni_pilot_cloud import BUCKET_NAME, INBOX_PREFIXES

# What the app reads and writes (src/omni_pilot/sync.py). Everything else belongs to the cloud backend.
APP_FILES = ("food_db.json", "food_mappings.yaml", "custom_foods.yaml", "exports/*")

# The one folder the phone may delete in: `My Workouts` removes its own automatic exports there.
PHONE_DELETES = "workouts/*"


class OmniPilotDataStack(Stack):
    """The private data bucket and two limited IAM users: the app's, which reads and writes the app's files, and the
    phone's, which can only upload to the Upload Inbox and delete its workouts there.
    """

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        bucket = s3.Bucket(
            self,
            "DataBucket",
            bucket_name=BUCKET_NAME,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            versioned=True,
            encryption=s3.BucketEncryption.S3_MANAGED,
            removal_policy=RemovalPolicy.RETAIN,
            lifecycle_rules=[
                s3.LifecycleRule(
                    noncurrent_version_expiration=Duration.days(30),
                    expired_object_delete_marker=True,
                ),
                # The Upload Inbox: everything in it is in archive/ within minutes.
                s3.LifecycleRule(prefix="workouts/", expiration=Duration.days(30)),
                s3.LifecycleRule(prefix="manual/", expiration=Duration.days(30)),
                s3.LifecycleRule(prefix="deleted/", expiration=Duration.days(30)),
                # The index is rewritten for every file and can be built again. S3 uses the shorter of two rules.
                s3.LifecycleRule(prefix="index/", noncurrent_version_expiration=Duration.days(3)),
            ],
        )

        user = iam.User(self, "AppUser", user_name="omni-pilot-app")
        user.add_to_policy(
            iam.PolicyStatement(effect=iam.Effect.ALLOW, actions=["s3:ListBucket"], resources=[bucket.bucket_arn])
        )
        user.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=["s3:GetObject", "s3:PutObject"],
                resources=[bucket.arn_for_objects(name) for name in APP_FILES],
            )
        )

        phone = iam.User(self, "PhoneUser", user_name="omni-pilot-phone")
        phone.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=["s3:PutObject"],
                resources=[bucket.arn_for_objects(f"{prefix}*") for prefix in INBOX_PREFIXES],
            )
        )
        phone.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=["s3:DeleteObject"],
                resources=[bucket.arn_for_objects(PHONE_DELETES)],
            )
        )

        CfnOutput(self, "BucketName", value=bucket.bucket_name)
        CfnOutput(self, "UserName", value=user.user_name)
        CfnOutput(self, "PhoneUserName", value=phone.user_name)
