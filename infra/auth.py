from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_cognito as cognito
from constructs import Construct


class Auth(Construct):
    RESOURCE_SERVER = "docs"

    def __init__(self, scope: Construct, construct_id: str, *, domain_prefix: str,
                 web_callback_urls: list[str]) -> None:
        super().__init__(scope, construct_id)
        self.user_pool = cognito.UserPool(
            self, "UserPool", self_sign_up_enabled=False, sign_in_aliases=cognito.SignInAliases(email=True),
            mfa=cognito.Mfa.OPTIONAL, mfa_second_factor=cognito.MfaSecondFactor(otp=True, sms=False),
            removal_policy=RemovalPolicy.RETAIN,
        )
        scopes = {
            name: cognito.ResourceServerScope(scope_name=name, scope_description=description)
            for name, description in (
                ("read", "Read document status and content"),
                ("write", "Upload documents through the managed Upload Service"),
                ("presign", "Obtain pre-signed direct-to-S3 uploads (internal clients)"),
            )
        }
        server = self.user_pool.add_resource_server("ResourceServer", identifier=self.RESOURCE_SERVER,
                                                    scopes=list(scopes.values()))

        def oauth(*names: str) -> list[cognito.OAuthScope]:
            return [cognito.OAuthScope.resource_server(server, scopes[n]) for n in names]

        def machine_client(construct_id: str, *names: str) -> cognito.UserPoolClient:
            return self.user_pool.add_client(
                construct_id, generate_secret=True, access_token_validity=Duration.hours(1),
                o_auth=cognito.OAuthSettings(flows=cognito.OAuthFlows(client_credentials=True), scopes=oauth(*names)),
            )

        self.domain = self.user_pool.add_domain(
            "Domain", cognito_domain=cognito.CognitoDomainOptions(domain_prefix=domain_prefix))
        # Internal integrations: pre-signed channel enabled by default.
        self.internal_client = machine_client("InternalServiceClient", "read", "write", "presign")
        # External partner template: managed channel only (one app client per partner).
        self.partner_client = machine_client("ExamplePartnerClient", "read", "write")
        # First-party SPA (browser users): authorization code + PKCE, internal channel.
        self.web_client = self.user_pool.add_client(
            "WebAppClient", generate_secret=False, prevent_user_existence_errors=True,
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, *oauth("read", "write", "presign")],
                callback_urls=web_callback_urls),
        )
        self.token_url = f"{self.domain.base_url()}/oauth2/token"

    @classmethod
    def scope(cls, name: str) -> str:
        return f"{cls.RESOURCE_SERVER}/{name}"

    @property
    def client_ids(self) -> list[str]:
        return [c.user_pool_client_id for c in (self.internal_client, self.partner_client, self.web_client)]

