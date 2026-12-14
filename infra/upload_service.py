from aws_cdk import Duration, Fn, Stack
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_ecs_patterns as ecs_patterns
from constructs import Construct

from .auth import Auth
from .common import container_image
from .policy_config import PolicyConfig
from .storage import Storage


class UploadService(Construct):
    """Managed channel (primary for external clients): FastAPI on Fargate behind an ALB."""

    def __init__(self, scope: Construct, construct_id: str, *, src: str, cluster: ecs.ICluster, storage: Storage,
                 auth: Auth, policy: PolicyConfig, api_base_url: str, certificate_arn: str | None,
                 allow_insecure_http: bool = False) -> None:
        super().__init__(scope, construct_id)
        if not certificate_arn and not allow_insecure_http:
            raise ValueError("Provide -c certificateArn=... (or -c allowInsecureHttp=true for dev only)")
        certificate = acm.Certificate.from_certificate_arn(self, "Certificate", certificate_arn) \
            if certificate_arn else None

        self.service = ecs_patterns.ApplicationLoadBalancedFargateService(
            self, "Service", cluster=cluster, cpu=1024, memory_limit_mib=2048, desired_count=2,
            ephemeral_storage_gib=50, public_load_balancer=True, certificate=certificate,
            redirect_http=certificate is not None,
            idle_timeout=Duration.seconds(120),  # >= upload time + sync wait budget
            circuit_breaker=ecs.DeploymentCircuitBreaker(rollback=True),
            task_image_options=ecs_patterns.ApplicationLoadBalancedTaskImageOptions(
                image=container_image(src, "upload_service/Dockerfile"), container_port=8080,
                environment={
                    "TABLE_NAME": storage.table.table_name,
                    "IDEMPOTENCY_TABLE": storage.idempotency_table.table_name,
                    "QUARANTINE_BUCKET": storage.quarantine.bucket_name,
                    "API_BASE_URL": api_base_url,
                    "AWS_REGION": Stack.of(self).region,
                    "COGNITO_USER_POOL_ID": auth.user_pool.user_pool_id,
                    "ALLOWED_CLIENT_IDS": Fn.join(",", auth.client_ids),
                    "SYNC_WAIT_SECONDS": "25",
                    "UPLOAD_CONCURRENCY": "4",
                    **policy.env_vars,
                }),
        )
        self.service.target_group.configure_health_check(path="/healthz", healthy_http_codes="200",
                                                         interval=Duration.seconds(15))
        # let in-flight uploads finish during deployments / scale-in
        self.service.target_group.set_attribute("deregistration_delay.timeout_seconds", "120")
        scaling = self.service.service.auto_scale_task_count(min_capacity=2, max_capacity=20)
        scaling.scale_on_cpu_utilization("Cpu", target_utilization_percent=60)
        scaling.scale_on_request_count("Requests", requests_per_target=600, target_group=self.service.target_group)

        self.task_role = self.service.task_definition.task_role
        storage.table.grant_read_write_data(self.task_role)
        storage.idempotency_table.grant_read_write_data(self.task_role)
        storage.quarantine.grant_put(self.task_role)
        storage.key.grant_encrypt_decrypt(self.task_role)  # SSE-KMS multipart uploads need kms:Decrypt
        policy.grant_read(self.task_role)
        scheme = "https" if certificate else "http"
        self.url = f"{scheme}://{self.service.load_balancer.load_balancer_dns_name}"

