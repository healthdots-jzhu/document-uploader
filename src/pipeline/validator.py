"""Layers L3 + L4 on the pinned quarantine version. Also computes the SHA-256."""
from __future__ import annotations

import hashlib
import tempfile
from typing import IO, Any

from aws_lambda_powertools import Logger

from docsvc_common.aws import s3_client
from docsvc_common.errors import DocumentRejected, ErrorCode
from docsvc_common.models import Status
from docsvc_common.policy import policy_source_from_env
from docsvc_common.repository import DocumentRepository
from docsvc_common.settings import Settings
from docsvc_common.validation import HEAD_BYTES, check_magic

from .deep_validation import validate_file

logger = Logger()
settings = Settings.from_env()
repo = DocumentRepository(settings.table_name)
policies = policy_source_from_env()
s3 = s3_client()
CHUNK = 1 << 20


def _stream(event: dict[str, Any], sink: IO[bytes] | None) -> tuple[str, bytes]:
    """Single pass over the object: SHA-256, leading bytes, optional copy to /tmp."""
    params = {"Bucket": event["bucket"], "Key": event["key"]}
    if event.get("versionId"):
        params["VersionId"] = event["versionId"]
    digest, head = hashlib.sha256(), bytearray()
    for chunk in s3.get_object(**params)["Body"].iter_chunks(CHUNK):
        digest.update(chunk)
        if len(head) < HEAD_BYTES:
            head += chunk[: HEAD_BYTES - len(head)]
        if sink is not None:
            sink.write(chunk)
    return digest.hexdigest(), bytes(head)


@logger.inject_lambda_context
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    document_id = event["documentId"]
    logger.append_keys(documentId=document_id)
    record = repo.transition(document_id, expected=[Status.UPLOADED, Status.VALIDATING, Status.SCANNING],
                             new=Status.VALIDATING)
    policy = policies.current()  # re-evaluated: policy changes since initiation apply
    rule = policy.rule_by_id(record.type_id, record.tenant_id)
    size = record.size_bytes or 0
    try:
        if rule is None:
            raise DocumentRejected(ErrorCode.TYPE_NOT_ALLOWED, f"Document type '{record.type_id}' is not accepted")
        if size > rule.max_size_bytes:
            raise DocumentRejected(ErrorCode.FILE_TOO_LARGE, f"File exceeds the {rule.max_size_mb} MB limit")
        deep = rule.deep_validator != "none" and size <= settings.deep_validation_max_mb * 1024 * 1024
        with tempfile.NamedTemporaryFile(suffix=f".{record.extension}") as tmp:
            sha256, head = _stream(event, tmp if deep else None)
            check_magic(rule, head, policy.types_for(record.tenant_id))
            if deep:
                tmp.flush()
                validate_file(rule, tmp.name)
    except DocumentRejected as exc:
        logger.info("Document rejected", extra=exc.as_dict())
        return {"verdict": "REJECT", "error": exc.as_dict()}
    repo.transition(document_id, expected=[Status.VALIDATING, Status.SCANNING], new=Status.SCANNING,
                    set_attrs={"sha256": sha256, "detectedTypeId": rule.type_id, "deepValidated": deep})
    return {"verdict": "PASS", "sha256": sha256}

