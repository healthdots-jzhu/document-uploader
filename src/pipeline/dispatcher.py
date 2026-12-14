"""S3 ObjectCreated (EventBridge → SQS) → one Step Functions execution per document.
Execution name = documentId, which deduplicates repeated events and replayed uploads."""
from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.batch import BatchProcessor, EventType, process_partial_response
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord

from docsvc_common.aws import client
from docsvc_common.keys import document_id_from_quarantine_key

logger = Logger()
processor = BatchProcessor(event_type=EventType.SQS)
sfn = client("stepfunctions")
STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]


def record_handler(record: SQSRecord) -> None:
    detail = json.loads(record.body)["detail"]
    key = detail["object"]["key"]
    try:
        document_id = document_id_from_quarantine_key(key)
    except ValueError:
        logger.warning("Ignoring object outside the ingest key layout", extra={"key": key})
        return
    payload = {
        "documentId": document_id,
        "bucket": detail["bucket"]["name"],
        "key": key,
        "versionId": detail["object"].get("version-id"),
        "size": detail["object"].get("size", 0),
    }
    try:
        sfn.start_execution(stateMachineArn=STATE_MACHINE_ARN, name=document_id, input=json.dumps(payload))
    except sfn.exceptions.ExecutionAlreadyExists:
        # Duplicate event, or a re-upload to the same key: the first version stays pinned.
        logger.info("Execution exists; event ignored", extra={"documentId": document_id})


@logger.inject_lambda_context
def handler(event: dict, context: Any) -> dict:
    return process_partial_response(event=event, record_handler=record_handler, processor=processor, context=context)

