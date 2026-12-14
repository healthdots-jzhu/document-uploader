from __future__ import annotations

import os

import jwt

from docsvc_common.auth import Principal


class InvalidToken(Exception):
    pass


class CognitoJwtVerifier:
    """Verifies Cognito access tokens locally (JWKS cached) – no network call per request."""

    def __init__(self, region: str, user_pool_id: str, allowed_client_ids: frozenset[str] = frozenset()):
        self.issuer = f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}"
        self._jwks = jwt.PyJWKClient(f"{self.issuer}/.well-known/jwks.json", cache_keys=True, lifespan=3600)
        self._allowed = allowed_client_ids

    @classmethod
    def from_env(cls) -> CognitoJwtVerifier:
        allowed = frozenset(filter(None, os.getenv("ALLOWED_CLIENT_IDS", "").split(",")))
        return cls(os.environ["AWS_REGION"], os.environ["COGNITO_USER_POOL_ID"], allowed)

    def verify(self, token: str) -> Principal:
        try:
            key = self._jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token, key, algorithms=["RS256"], issuer=self.issuer, leeway=30,
                options={"verify_aud": False, "require": ["exp", "iat", "iss", "sub", "token_use"]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidToken(str(exc)) from exc
        if claims.get("token_use") != "access":
            raise InvalidToken("an access token is required")
        if self._allowed and claims.get("client_id") not in self._allowed:
            raise InvalidToken("client is not allowed")
        return Principal.from_claims(claims)

