"""Configurable document-type policy, delivered through AWS AppConfig."""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic.alias_generators import to_camel

from .aws import client
from .errors import PolicyUnavailable

log = logging.getLogger(__name__)
MB = 1024 * 1024


class _Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True, extra="forbid")


class MagicSignature(_Model):
    offset: int = Field(default=0, ge=0, le=65_536)
    hex: str

    @field_validator("hex")
    @classmethod
    def _valid_hex(cls, value: str) -> str:
        if not bytes.fromhex(value):
            raise ValueError("empty signature")
        return value.upper()

    def matches(self, head: bytes) -> bool:
        signature = bytes.fromhex(self.hex)
        return head[self.offset : self.offset + len(signature)] == signature


class DocumentTypeRule(_Model):
    type_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    extensions: tuple[str, ...] = Field(min_length=1)
    mime_types: tuple[str, ...] = Field(min_length=1)
    magic_bytes: tuple[MagicSignature, ...] = Field(min_length=1)
    max_size_mb: int = Field(gt=0, le=5 * 1024)
    deep_validator: Literal["pdf", "ooxml", "none"] = "none"
    rules: dict[str, Any] = Field(default_factory=dict)

    @field_validator("extensions")
    @classmethod
    def _normalize_extensions(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(v.lower().lstrip(".") for v in values)

    @field_validator("mime_types")
    @classmethod
    def _normalize_mime_types(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(v.lower() for v in values)

    @property
    def max_size_bytes(self) -> int:
        return self.max_size_mb * MB

    @property
    def canonical_mime_type(self) -> str:
        return self.mime_types[0]

    def matches_magic(self, head: bytes) -> bool:
        return any(sig.matches(head) for sig in self.magic_bytes)


class DocumentTypePolicy(_Model):
    profile_id: str
    max_files_per_request: int = Field(default=25, gt=0, le=100)
    max_request_size_mb: int = Field(default=100, gt=0)
    allowed_types: tuple[DocumentTypeRule, ...] = Field(min_length=1)
    tenant_overrides: dict[str, tuple[str, ...]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> DocumentTypePolicy:
        owners: dict[str, str] = {}
        for rule in self.allowed_types:
            for ext in rule.extensions:
                if ext in owners:
                    raise ValueError(f"extension '.{ext}' mapped to '{owners[ext]}' and '{rule.type_id}'")
                owners[ext] = rule.type_id
        known = {r.type_id for r in self.allowed_types}
        for tenant, type_ids in self.tenant_overrides.items():
            if unknown := set(type_ids) - known:
                raise ValueError(f"tenant '{tenant}' references unknown types {sorted(unknown)}")
        return self

    @property
    def max_request_size_bytes(self) -> int:
        return self.max_request_size_mb * MB

    def types_for(self, tenant_id: str | None) -> tuple[DocumentTypeRule, ...]:
        allowed = self.tenant_overrides.get(tenant_id) if tenant_id else None
        if allowed is None:
            return self.allowed_types
        return tuple(r for r in self.allowed_types if r.type_id in allowed)

    def rule_for_extension(self, extension: str, tenant_id: str | None) -> DocumentTypeRule | None:
        return next((r for r in self.types_for(tenant_id) if extension in r.extensions), None)

    def rule_by_id(self, type_id: str | None, tenant_id: str | None) -> DocumentTypeRule | None:
        return next((r for r in self.types_for(tenant_id) if r.type_id == type_id), None)


class PolicySource(Protocol):
    def current(self) -> DocumentTypePolicy: ...


class StaticPolicySource:
    """For local development and tests."""

    def __init__(self, policy: DocumentTypePolicy) -> None:
        self._policy = policy

    @classmethod
    def from_file(cls, path: str | Path) -> StaticPolicySource:
        return cls(DocumentTypePolicy.model_validate_json(Path(path).read_text()))

    def current(self) -> DocumentTypePolicy:
        return self._policy


class AppConfigPolicySource:
    """Polls AppConfig (appconfigdata API) with in-process caching.

    Fail-safe: serves the last good policy when AppConfig is unreachable or a newly
    deployed version is invalid; fails closed if no policy was ever loaded.
    """

    def __init__(self, application: str, environment: str, profile: str, poll_seconds: int = 45) -> None:
        self._ids = {
            "ApplicationIdentifier": application,
            "EnvironmentIdentifier": environment,
            "ConfigurationProfileIdentifier": profile,
        }
        self._poll_seconds = poll_seconds
        self._client = client("appconfigdata")
        self._lock = threading.Lock()
        self._token: str | None = None
        self._policy: DocumentTypePolicy | None = None
        self._next_poll = 0.0

    def current(self) -> DocumentTypePolicy:
        with self._lock:
            if self._policy is None or time.monotonic() >= self._next_poll:
                self._refresh()
            if self._policy is None:
                raise PolicyUnavailable("document type policy could not be loaded")
            return self._policy

    def _refresh(self) -> None:
        try:
            if self._token is None:
                self._token = self._client.start_configuration_session(
                    **self._ids, RequiredMinimumPollIntervalInSeconds=self._poll_seconds
                )["InitialConfigurationToken"]
            response = self._client.get_latest_configuration(ConfigurationToken=self._token)
            self._token = response["NextPollConfigurationToken"]
            self._next_poll = time.monotonic() + response.get("NextPollIntervalInSeconds", self._poll_seconds)
            body = response["Configuration"].read()
            if body:  # empty body means "unchanged since last poll"
                self._policy = DocumentTypePolicy.model_validate_json(body)
                log.info("Loaded document type policy '%s'", self._policy.profile_id)
        except ValidationError:
            log.exception("Invalid document type policy received; keeping previous version")
            self._next_poll = time.monotonic() + self._poll_seconds
        except Exception:
            log.exception("AppConfig poll failed")
            self._token = None  # session token may have expired; start a new session
            self._next_poll = time.monotonic() + min(self._poll_seconds, 10)


def policy_source_from_env() -> PolicySource:
    if path := os.getenv("POLICY_FILE"):
        return StaticPolicySource.from_file(path)
    return AppConfigPolicySource(
        os.environ["APPCONFIG_APPLICATION"], os.environ["APPCONFIG_ENVIRONMENT"], os.environ["APPCONFIG_PROFILE"]
    )

