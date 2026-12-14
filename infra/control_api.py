from aws_cdk import Duration
from aws_cdk import aws_apigateway as apigw
from constructs import Construct

from .auth import Auth
from .common import docker_function
from .policy_config import PolicyConfig
from .storage import Storage


class ControlApi(Construct):
    def __init__(self, scope: Construct, construct_id: str, *, src: str, storage: Storage, auth: Auth,
                 policy: PolicyConfig, cors_origins: list[str]) -> None:
        super().__init__(scope, construct_id)
        self.handler = docker_function(
            self, "Handler", src=src, handler="control_api.handler.handler", timeout=Duration.seconds(15),
            environment={
                "TABLE_NAME": storage.table.table_name,
                "IDEMPOTENCY_TABLE": storage.idempotency_table.table_name,
                "QUARANTINE_BUCKET": storage.quarantine.bucket_name,
                "PRESIGN_EXPIRY_SECONDS": "900",
                "CORS_ALLOW_ORIGIN": cors_origins[0],
                "POWERTOOLS_SERVICE_NAME": "docsvc-control-api",
                **policy.env_vars,
            },
        )
        storage.table.grant_read_write_data(self.handler)
        storage.idempotency_table.grant_read_write_data(self.handler)
        storage.quarantine.grant_put(self.handler)  # signs pre-signed POSTs
        storage.documents.grant_read(self.handler)  # signs pre-signed GETs (CLEAN objects only)
        policy.grant_read(self.handler)

        self.api = apigw.RestApi(
            self, "Api", rest_api_name="docsvc-control-api", cloud_watch_role=False,
            deploy_options=apigw.StageOptions(stage_name="prod", throttling_rate_limit=500,
                                              throttling_burst_limit=1000, metrics_enabled=True,
                                              tracing_enabled=True),
            default_cors_preflight_options=apigw.CorsOptions(
                allow_origins=cors_origins, allow_methods=["GET", "POST", "OPTIONS"],
                allow_headers=["Authorization", "Content-Type", "Idempotency-Key"]),
        )
        self.api.add_gateway_response("Default4xx", type=apigw.ResponseType.DEFAULT_4_XX,
                                      response_headers={"Access-Control-Allow-Origin": f"'{cors_origins[0]}'"})
        authorizer = apigw.CognitoUserPoolsAuthorizer(self, "Authorizer", cognito_user_pools=[auth.user_pool])
        integration = apigw.LambdaIntegration(self.handler)

        def route(resource: apigw.IResource, method: str, scope_name: str) -> None:
            resource.add_method(method, integration, authorizer=authorizer,
                                authorization_type=apigw.AuthorizationType.COGNITO,
                                authorization_scopes=[auth.scope(scope_name)])

        v1 = self.api.root.add_resource("v1")
        route(v1.add_resource("uploads"), "POST", "presign")  # internal channel, scope-gated
        document = v1.add_resource("documents").add_resource("{documentId}")
        route(document, "GET", "read")
        route(document.add_resource("content"), "GET", "read")
        route(v1.add_resource("batches").add_resource("{batchId}"), "GET", "read")
        route(v1.add_resource("document-types"), "GET", "read")
        self.base_url = self.api.url

