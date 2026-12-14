from aws_cdk import Duration, Size
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

PLATFORM = ecr_assets.Platform.LINUX_AMD64


def docker_function(scope: Construct, construct_id: str, *, src: str, handler: str, environment: dict[str, str],
                    timeout: Duration = Duration.seconds(30), memory_mib: int = 512,
                    ephemeral_mib: int = 512) -> lambda_.DockerImageFunction:
    return lambda_.DockerImageFunction(
        scope, construct_id,
        code=lambda_.DockerImageCode.from_image_asset(src, file="Dockerfile.lambda", cmd=[handler], platform=PLATFORM),
        environment=environment, timeout=timeout, memory_size=memory_mib,
        ephemeral_storage_size=Size.mebibytes(ephemeral_mib), tracing=lambda_.Tracing.ACTIVE,
        log_group=logs.LogGroup(scope, f"{construct_id}Logs", retention=logs.RetentionDays.ONE_MONTH),
    )


def container_image(directory: str, dockerfile: str = "Dockerfile") -> ecs.ContainerImage:
    return ecs.ContainerImage.from_asset(directory, file=dockerfile, platform=PLATFORM)

