from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_sns as sns
from constructs import Construct


class Storage(Construct):
    def __init__(self, scope: Construct, construct_id: str, *, cors_origins: list[str],
                 ephemeral: bool = False) -> None:
        super().__init__(scope, construct_id)
        # Ephemeral (dev/test) stacks delete their data on `cdk destroy`; the stack-level aspect
        # covers every other resource. Buckets must opt in here: emptying them (all object
        # versions) needs CDK's auto-delete custom resource.
        removal = RemovalPolicy.DESTROY if ephemeral else RemovalPolicy.RETAIN
        self.key = kms.Key(self, "DataKey", enable_key_rotation=True, description="docsvc data encryption",
                           removal_policy=removal, pending_window=Duration.days(7) if ephemeral else None)
        common = dict(
            encryption=s3.BucketEncryption.KMS, encryption_key=self.key, bucket_key_enabled=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL, enforce_ssl=True, minimum_tls_version=1.2,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED, versioned=True,
            removal_policy=removal, auto_delete_objects=ephemeral,
        )
        # Staging area: versioned so the workflow can pin the exact uploaded version.
        self.quarantine = s3.Bucket(
            self, "Quarantine", **common, event_bridge_enabled=True,
            lifecycle_rules=[s3.LifecycleRule(
                expiration=Duration.days(7), noncurrent_version_expiration=Duration.days(1),
                abort_incomplete_multipart_upload_after=Duration.days(1))],
            cors=[s3.CorsRule(allowed_methods=[s3.HttpMethods.POST], allowed_origins=cors_origins,
                              allowed_headers=["*"], max_age=3000)],
        )
        self.documents = s3.Bucket(
            self, "Documents", **common,
            lifecycle_rules=[s3.LifecycleRule(
                transitions=[s3.Transition(storage_class=s3.StorageClass.INTELLIGENT_TIERING,
                                           transition_after=Duration.days(30))],
                noncurrent_version_expiration=Duration.days(30))],
        )
        self.forensics = s3.Bucket(self, "Forensics", **common,
                                   lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(180))])

        self.table = dynamodb.TableV2(
            self, "DocumentsTable",
            partition_key=dynamodb.Attribute(name="documentId", type=dynamodb.AttributeType.STRING),
            billing=dynamodb.Billing.on_demand(), point_in_time_recovery=True,
            encryption=dynamodb.TableEncryptionV2.customer_managed_key(self.key),
            time_to_live_attribute="ttl", dynamo_stream=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
            global_secondary_indexes=[
                dynamodb.GlobalSecondaryIndexPropsV2(
                    index_name="ByOwner",
                    partition_key=dynamodb.Attribute(name="ownerId", type=dynamodb.AttributeType.STRING),
                    sort_key=dynamodb.Attribute(name="createdAt", type=dynamodb.AttributeType.STRING)),
                dynamodb.GlobalSecondaryIndexPropsV2(
                    index_name="ByBatch",
                    partition_key=dynamodb.Attribute(name="batchId", type=dynamodb.AttributeType.STRING),
                    sort_key=dynamodb.Attribute(name="documentId", type=dynamodb.AttributeType.STRING)),
            ],
            removal_policy=RemovalPolicy.RETAIN,
        )
        self.idempotency_table = dynamodb.TableV2(
            self, "IdempotencyTable",
            partition_key=dynamodb.Attribute(name="pk", type=dynamodb.AttributeType.STRING),
            billing=dynamodb.Billing.on_demand(), time_to_live_attribute="ttl",
            encryption=dynamodb.TableEncryptionV2.customer_managed_key(self.key),
            removal_policy=RemovalPolicy.DESTROY,
        )
        self.alerts = sns.Topic(self, "SecurityAlerts", display_name="docsvc security alerts")

    @staticmethod
    def _deny_writes_except(bucket: s3.Bucket, writers: list[iam.IRole]) -> None:
        bucket.add_to_resource_policy(iam.PolicyStatement(
            sid="DenyUnexpectedWriters", effect=iam.Effect.DENY, principals=[iam.AnyPrincipal()],
            actions=["s3:PutObject"], resources=[bucket.arn_for_objects("*")],
            conditions={"ArnNotEquals": {"aws:PrincipalArn": [w.role_arn for w in writers]}},
        ))

    def lock_down(self, *, quarantine_writers: list[iam.IRole], document_writers: list[iam.IRole]) -> None:
        """Bucket-policy guardrails independent of IAM policies (defense in depth)."""
        self._deny_writes_except(self.quarantine, quarantine_writers)
        self._deny_writes_except(self.documents, document_writers)
        self.documents.add_to_resource_policy(iam.PolicyStatement(
            sid="DenyReadingUnscannedObjects", effect=iam.Effect.DENY, principals=[iam.AnyPrincipal()],
            actions=["s3:GetObject", "s3:GetObjectVersion"], resources=[self.documents.arn_for_objects("*")],
            conditions={"StringNotEquals": {"s3:ExistingObjectTag/scan-status": "CLEAN"}},
        ))

