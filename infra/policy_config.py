from pathlib import Path

from aws_cdk import Stack
from aws_cdk import aws_appconfig as appconfig
from aws_cdk import aws_iam as iam
from constructs import Construct


class PolicyConfig(Construct):
    """Document-type policy as an AppConfig hosted configuration (hot-reloadable)."""

    def __init__(self, scope: Construct, construct_id: str, *, policy_file: str) -> None:
        super().__init__(scope, construct_id)
        self._app = appconfig.CfnApplication(self, "Application", name="docsvc")
        self._env = appconfig.CfnEnvironment(self, "Environment", application_id=self._app.ref, name="default")
        self._profile = appconfig.CfnConfigurationProfile(
            self, "Profile", application_id=self._app.ref, name="document-types",
            location_uri="hosted", type="AWS.Freeform")
        version = appconfig.CfnHostedConfigurationVersion(
            self, "Version", application_id=self._app.ref, configuration_profile_id=self._profile.ref,
            content=Path(policy_file).read_text(), content_type="application/json")
        # Production: use a gradual strategy with CloudWatch alarm rollback.
        appconfig.CfnDeployment(
            self, "Deployment", application_id=self._app.ref, environment_id=self._env.ref,
            configuration_profile_id=self._profile.ref, configuration_version=version.ref,
            deployment_strategy_id="AppConfig.AllAtOnce")
        self.env_vars = {"APPCONFIG_APPLICATION": self._app.ref, "APPCONFIG_ENVIRONMENT": self._env.ref,
                         "APPCONFIG_PROFILE": self._profile.ref}

    def grant_read(self, grantee: iam.IGrantable) -> None:
        stack = Stack.of(self)
        arn = (f"arn:{stack.partition}:appconfig:{stack.region}:{stack.account}:application/{self._app.ref}"
               f"/environment/{self._env.ref}/configuration/{self._profile.ref}")
        iam.Grant.add_to_principal(
            grantee=grantee, resource_arns=[arn],
            actions=["appconfig:StartConfigurationSession", "appconfig:GetLatestConfiguration"])

