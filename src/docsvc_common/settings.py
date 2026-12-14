from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    table_name: str
    quarantine_bucket: str
    idempotency_table: str | None = None
    documents_bucket: str | None = None
    forensics_bucket: str | None = None
    alert_topic_arn: str | None = None
    api_base_url: str = ""
    presign_expiry_seconds: int = 900
    pending_ttl_seconds: int = 86_400
    sync_wait_seconds: float = 25.0
    upload_concurrency: int = 4
    deep_validation_max_mb: int = 1024

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        return cls(
            table_name=env["TABLE_NAME"],
            quarantine_bucket=env["QUARANTINE_BUCKET"],
            idempotency_table=env.get("IDEMPOTENCY_TABLE"),
            documents_bucket=env.get("DOCUMENTS_BUCKET"),
            forensics_bucket=env.get("FORENSICS_BUCKET"),
            alert_topic_arn=env.get("ALERT_TOPIC_ARN"),
            api_base_url=env.get("API_BASE_URL", "").rstrip("/"),
            presign_expiry_seconds=int(env.get("PRESIGN_EXPIRY_SECONDS", 900)),
            pending_ttl_seconds=int(env.get("PENDING_TTL_SECONDS", 86_400)),
            sync_wait_seconds=float(env.get("SYNC_WAIT_SECONDS", 25)),
            upload_concurrency=int(env.get("UPLOAD_CONCURRENCY", 4)),
            deep_validation_max_mb=int(env.get("DEEP_VALIDATION_MAX_MB", 1024)),
        )

