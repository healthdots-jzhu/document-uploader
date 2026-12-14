from aws_cdk import Duration
from aws_cdk import aws_applicationautoscaling as appscaling
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_ecs_patterns as ecs_patterns
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_stepfunctions as sfn
from constructs import Construct

from .common import container_image
from .storage import Storage


class Scanner(Construct):
    """ClamAV fleet: Python worker + clamd sidecar per task, scaled on scan-queue depth."""

    def __init__(self, scope: Construct, construct_id: str, *, src: str, cluster: ecs.ICluster, storage: Storage,
                 queue: sqs.IQueue, state_machine: sfn.IStateMachine) -> None:
        super().__init__(scope, construct_id)
        self.service = ecs_patterns.QueueProcessingFargateService(
            self, "Service", cluster=cluster, queue=queue, cpu=2048, memory_limit_mib=6144,
            image=container_image(src, "scanner/Dockerfile"),
            environment={"QUEUE_URL": queue.queue_url, "CLAMD_HOST": "127.0.0.1", "CLAMD_PORT": "3310",
                         "CONCURRENCY": "4", "MAX_SCAN_BYTES": str(1100 * 1024 * 1024)},
            min_scaling_capacity=1,  # clamd needs ~1 min to load signatures: keep one warm
            max_scaling_capacity=10,
            scaling_steps=[appscaling.ScalingInterval(upper=0, change=-1),
                           appscaling.ScalingInterval(lower=20, change=+1),
                           appscaling.ScalingInterval(lower=200, change=+3)],
            task_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            circuit_breaker=ecs.DeploymentCircuitBreaker(rollback=True),
        )
        task = self.service.task_definition
        clamav = task.add_container(
            "clamav", image=container_image(f"{src}/scanner/clamav"), essential=True, memory_reservation_mib=4096,
            logging=ecs.LogDrivers.aws_logs(stream_prefix="clamav"),
            health_check=ecs.HealthCheck(command=["CMD", "/usr/local/bin/healthcheck.sh"],
                                         interval=Duration.seconds(30), timeout=Duration.seconds(10),
                                         retries=3, start_period=Duration.seconds(300)),
        )
        task.default_container.add_container_dependencies(
            ecs.ContainerDependency(container=clamav, condition=ecs.ContainerDependencyCondition.HEALTHY))
        storage.quarantine.grant_read(task.task_role)
        state_machine.grant_task_response(task.task_role)

