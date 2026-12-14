from pathlib import Path

import jsii
from aws_cdk import Aspects, CfnOutput, CfnResource, IAspect, RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecs as ecs
from constructs import Construct, IConstruct

from .auth import Auth
from .control_api import ControlApi
from .pipeline import Pipeline
from .policy_config import PolicyConfig
from .scanner import Scanner
from .storage import Storage
from .upload_service import UploadService

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / "src")
POLICY_FILE = str(ROOT / "config" / "document-types.json")


def _flag(value: object) -> bool:
    """Context flags arrive as JSON booleans (cdk.json) or strings (-c key=value)."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value)


@jsii.implements(IAspect)
class _DestroyOnDelete:
    """Ephemeral stacks: every resource, stateful ones included, is deleted with the stack."""

    def visit(self, node: IConstruct) -> None:
        if isinstance(node, CfnResource):
            node.apply_removal_policy(RemovalPolicy.DESTROY)


class DocumentServiceStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        ctx = self.node.try_get_context
        ephemeral = _flag(ctx("ephemeral"))
        domain_prefix = ctx("cognitoDomainPrefix")
        if not domain_prefix or domain_prefix.startswith("CHANGE-ME"):
            raise ValueError("Set a globally unique -c cognitoDomainPrefix=...")
        cors_origins = ctx("corsOrigins") or ["http://localhost:3000"]

        vpc = ec2.Vpc(
            self, "Vpc", max_azs=2, nat_gateways=1,
            subnet_configuration=[
                ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24),
                ec2.SubnetConfiguration(name="private", subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS,
                                        cidr_mask=20),
            ],
            gateway_endpoints={  # free, keeps S3/DynamoDB traffic off the NAT gateway
                "S3": ec2.GatewayVpcEndpointOptions(service=ec2.GatewayVpcEndpointAwsService.S3),
                "DynamoDB": ec2.GatewayVpcEndpointOptions(service=ec2.GatewayVpcEndpointAwsService.DYNAMODB),
            },
        )
        cluster = ecs.Cluster(self, "Cluster", vpc=vpc)

        storage = Storage(self, "Storage", cors_origins=cors_origins, ephemeral=ephemeral)
        auth = Auth(self, "Auth", domain_prefix=domain_prefix,
                    web_callback_urls=ctx("webCallbackUrls") or ["http://localhost:3000/callback"])
        policy = PolicyConfig(self, "DocumentTypes", policy_file=POLICY_FILE)
        pipeline = Pipeline(self, "Pipeline", src=SRC, storage=storage, policy=policy)
        Scanner(self, "Scanner", src=SRC, cluster=cluster, storage=storage,
                queue=pipeline.scan_queue, state_machine=pipeline.state_machine)
        api = ControlApi(self, "ControlApi", src=SRC, storage=storage, auth=auth, policy=policy,
                         cors_origins=cors_origins)
        upload = UploadService(self, "UploadService", src=SRC, cluster=cluster, storage=storage, auth=auth,
                               policy=policy, api_base_url=api.base_url, certificate_arn=ctx("certificateArn"),
                               allow_insecure_http=_flag(ctx("allowInsecureHttp")))
        storage.lock_down(quarantine_writers=[api.handler.role, upload.task_role],
                          document_writers=[pipeline.promote_role])
        if ephemeral:
            Aspects.of(self).add(_DestroyOnDelete())

        for name, value in {
            "ControlApiUrl": api.base_url,
            "UploadServiceUrl": upload.url,
            "TokenUrl": auth.token_url,
            "UserPoolId": auth.user_pool.user_pool_id,
            "InternalClientId": auth.internal_client.user_pool_client_id,
            "PartnerClientId": auth.partner_client.user_pool_client_id,
            "WebClientId": auth.web_client.user_pool_client_id,
            "QuarantineBucket": storage.quarantine.bucket_name,
            "DocumentsBucket": storage.documents.bucket_name,
            "DocumentsTable": storage.table.table_name,
        }.items():
            CfnOutput(self, name, value=value)

