from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Principal:
    """Caller identity derived exclusively from a verified access token."""

    owner_id: str  # Cognito 'sub': user sub, or the app client id for client-credentials
    client_id: str | None
    tenant_id: str | None
    scopes: frozenset[str]

    @classmethod
    def from_claims(cls, claims: Mapping[str, Any]) -> Principal:
        sub = claims.get("sub")
        if not sub:
            raise ValueError("token has no subject")
        return cls(
            owner_id=str(sub),
            client_id=claims.get("client_id"),
            tenant_id=claims.get("custom:tenant_id") or claims.get("tenant_id"),
            scopes=frozenset(str(claims.get("scope", "")).split()),
        )

