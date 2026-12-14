"""Consumes scan jobs (Step Functions task tokens) from SQS and scans the pinned S3 object
version via the clamd sidecar. Transient failures are retried via SQS redelivery."""
from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from botocore.exceptions import ClientError

from docsvc_common.aws import client, s3_client
from docsvc_common.logconfig import configure_logging
from docsvc_common.util import iso, utc_now

from .clamd import ClamdClient, ClamdUnavailable, ClamdVersion, ScanResult

configure_logging()
log = logging.getLogger("scanner")

QUEUE_URL = os.environ["QUEUE_URL"]
CONCURRENCY = int(os.getenv("CONCURRENCY", "4"))
MAX_SCAN_BYTES = int(os.getenv("MAX_SCAN_BYTES", str(1100 * 1024 * 1024)))  # == clamd StreamMaxLength
HEARTBEAT_SECONDS = int(os.getenv("HEARTBEAT_SECONDS", "60"))
VISIBILITY_SECONDS = int(os.getenv("VISIBILITY_SECONDS", "300"))
STALE_TOKEN_ERRORS = {"TaskTimedOut", "TaskDoesNotExist", "InvalidToken"}
MISSING_OBJECT_ERRORS = {"NoSuchKey", "NoSuchVersion", "404", "AccessDenied"}

sqs, sfn, s3 = client("sqs"), client("stepfunctions"), s3_client()
clamd = ClamdClient(os.getenv("CLAMD_HOST", "127.0.0.1"), int(os.getenv("CLAMD_PORT", "3310")))
stop = threading.Event()
_version_cache: tuple[float, ClamdVersion] | None = None


def engine_version() -> ClamdVersion:
    global _version_cache
    if _version_cache is None or time.monotonic() - _version_cache[0] > 300:
        try:
            _version_cache = (time.monotonic(), clamd.version())
        except (ClamdUnavailable, OSError):
            return _version_cache[1] if _version_cache else ClamdVersion("unknown", None)
    return _version_cache[1]


class Heartbeat:
    """Keeps the Step Functions task and the SQS message alive during long scans."""

    def __init__(self, token: str, receipt_handle: str) -> None:
        self._token, self._receipt = token, receipt_handle
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._done.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._done.wait(HEARTBEAT_SECONDS):
            try:
                sfn.send_task_heartbeat(taskToken=self._token)
                sqs.change_message_visibility(QueueUrl=QUEUE_URL, ReceiptHandle=self._receipt,
                                              VisibilityTimeout=VISIBILITY_SECONDS)
            except ClientError:
                log.warning("Heartbeat failed", exc_info=True)


def scan_object(job: dict[str, Any]) -> ScanResult:
    params = {"Bucket": job["bucket"], "Key": job["key"]}
    if job.get("versionId"):
        params["VersionId"] = job["versionId"]
    obj = s3.get_object(**params)
    body = obj["Body"]
    try:
        if obj["ContentLength"] > MAX_SCAN_BYTES:
            return ScanResult("ERROR", detail=f"Object exceeds scanner limit of {MAX_SCAN_BYTES} bytes")
        return clamd.scan_stream(body.iter_chunks(1 << 20))
    finally:
        body.close()


def _fail_task(token: str, error: str, cause: str) -> None:
    try:
        sfn.send_task_failure(taskToken=token, error=error, cause=cause[:32_000])
    except ClientError as err:
        if err.response["Error"]["Code"] not in STALE_TOKEN_ERRORS:
            raise


def handle(message: dict[str, Any]) -> None:
    job = json.loads(message["Body"])
    token, document_id = job["taskToken"], job.get("documentId")
    try:
        with Heartbeat(token, message["ReceiptHandle"]):
            result = scan_object(job)
        version = engine_version()
        output = {"verdict": result.verdict, "signature": result.signature, "detail": result.detail,
                  "engine": "clamav", "engineVersion": version.engine, "signatureVersion": version.signatures,
                  "scannedAt": iso(utc_now())}
        log.info("Scan complete", extra={"documentId": document_id, **output})
        sfn.send_task_success(taskToken=token, output=json.dumps(output))
    except ClamdUnavailable:
        log.warning("clamd unavailable; job will be redelivered", extra={"documentId": document_id}, exc_info=True)
        return  # no ack → SQS redelivers after the visibility timeout
    except ClientError as err:
        code = err.response["Error"]["Code"]
        if code in STALE_TOKEN_ERRORS:
            log.warning("Stale task token; dropping job", extra={"documentId": document_id})
        elif code in MISSING_OBJECT_ERRORS:
            _fail_task(token, "ObjectUnavailable", f"{code}: {job['key']}")
        else:
            log.exception("Transient AWS error; job will be redelivered")
            return
    sqs.delete_message(QueueUrl=QUEUE_URL, ReceiptHandle=message["ReceiptHandle"])


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    clamd.wait_until_ready()
    log.info("Scanner ready", extra={"engine": engine_version().engine, "concurrency": CONCURRENCY})
    slots = threading.BoundedSemaphore(CONCURRENCY)

    def run(message: dict[str, Any]) -> None:
        try:
            handle(message)
        except Exception:
            log.exception("Unhandled error; job will be redelivered")
        finally:
            slots.release()

    with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        while not stop.is_set():
            slots.acquire()  # only receive what we can process right now (backpressure)
            free = 1
            while free < min(CONCURRENCY, 10) and slots.acquire(blocking=False):
                free += 1
            try:
                messages = sqs.receive_message(QueueUrl=QUEUE_URL, MaxNumberOfMessages=free, WaitTimeSeconds=20,
                                               VisibilityTimeout=VISIBILITY_SECONDS).get("Messages", [])
            except ClientError:
                log.exception("receive_message failed")
                messages = []
                stop.wait(5)
            for _ in range(free - len(messages)):
                slots.release()
            for message in messages:
                pool.submit(run, message)
    log.info("Scanner stopped")


if __name__ == "__main__":
    main()

