from __future__ import annotations

import json
import time
from collections.abc import Iterable, Sequence
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from .aws import dynamodb_resource
from .errors import IdempotencyInProgress, IdempotencyMismatch, StateConflict
from .models import DocumentRecord, Status
from .util import chunks, iso, utc_now


def _condition_failed(err: ClientError) -> bool:
    return err.response["Error"]["Code"] in ("ConditionalCheckFailedException", "TransactionCanceledException")


class DocumentRepository:
    def __init__(self, table_name: str, resource: Any = None) -> None:
        self._ddb = resource or dynamodb_resource()
        self._table = self._ddb.Table(table_name)

    def create_many(self, records: Sequence[DocumentRecord]) -> None:
        """Atomically create the records of one request (fails if any id already exists)."""
        for part in chunks(list(records), 100):
            # The resource's client serializes native Python types.
            self._ddb.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table.name,
                            "Item": record.to_item(),
                            "ConditionExpression": "attribute_not_exists(documentId)",
                        }
                    }
                    for record in part
                ]
            )

    def get(self, document_id: str, *, consistent: bool = False) -> DocumentRecord | None:
        item = self._table.get_item(Key={"documentId": document_id}, ConsistentRead=consistent).get("Item")
        return DocumentRecord.from_item(item) if item else None

    def batch_get(self, document_ids: Sequence[str], *, consistent: bool = True) -> list[DocumentRecord]:
        records: list[DocumentRecord] = []
        for part in chunks(list(document_ids), 100):
            request = {self._table.name: {"Keys": [{"documentId": i} for i in part], "ConsistentRead": consistent}}
            while request:
                response = self._ddb.batch_get_item(RequestItems=request)
                records += [DocumentRecord.from_item(i) for i in response["Responses"].get(self._table.name, [])]
                request = response.get("UnprocessedKeys") or None
                if request:
                    time.sleep(0.1)
        return records

    def list_batch(self, batch_id: str) -> list[DocumentRecord]:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {"IndexName": "ByBatch", "KeyConditionExpression": Key("batchId").eq(batch_id)}
        while True:
            response = self._table.query(**kwargs)
            items += response["Items"]
            if "LastEvaluatedKey" not in response:
                return [DocumentRecord.from_item(i) for i in items]
            kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def transition(
        self,
        document_id: str,
        *,
        expected: Iterable[Status],
        new: Status,
        set_attrs: dict[str, Any] | None = None,
        remove: Sequence[str] = (),
    ) -> DocumentRecord:
        """Conditional state change: succeeds only if the current status is in `expected`.
        `set_attrs` / `remove` use DynamoDB (camelCase) attribute names."""
        expected = list(dict.fromkeys(expected))
        names = {"#status": "status", "#updatedAt": "updatedAt"}
        values: dict[str, Any] = {":new": new.value, ":now": iso(utc_now())}
        sets = ["#status = :new", "#updatedAt = :now"]
        attrs = {k: v for k, v in (set_attrs or {}).items() if v is not None}
        for i, (attr, value) in enumerate(attrs.items()):
            names[f"#s{i}"], values[f":s{i}"] = attr, value
            sets.append(f"#s{i} = :s{i}")
        expression = "SET " + ", ".join(sets)
        if remove:
            names.update({f"#r{i}": attr for i, attr in enumerate(remove)})
            expression += " REMOVE " + ", ".join(f"#r{i}" for i in range(len(remove)))
        placeholders = []
        for i, status in enumerate(expected):
            values[f":e{i}"] = status.value
            placeholders.append(f":e{i}")
        try:
            response = self._table.update_item(
                Key={"documentId": document_id},
                UpdateExpression=expression,
                ConditionExpression=f"attribute_exists(documentId) AND #status IN ({', '.join(placeholders)})",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ReturnValues="ALL_NEW",
            )
        except ClientError as err:
            if _condition_failed(err):
                raise StateConflict(f"{document_id}: cannot move to {new} from outside {expected}") from err
            raise
        return DocumentRecord.from_item(response["Attributes"])


class IdempotencyStore:
    """Idempotency-Key support: replays the stored response of a completed request."""

    IN_PROGRESS, COMPLETED = "IN_PROGRESS", "COMPLETED"

    def __init__(self, table_name: str, resource: Any = None, lock_seconds: int = 120) -> None:
        self._table = (resource or dynamodb_resource()).Table(table_name)
        self._lock_seconds = lock_seconds

    def begin(self, scope: str, key: str, fingerprint: str, ttl_seconds: int) -> dict[str, Any] | None:
        pk, now = f"{scope}#{key}", int(time.time())
        try:
            self._table.put_item(
                Item={"pk": pk, "state": self.IN_PROGRESS, "fingerprint": fingerprint,
                      "lockedUntil": now + self._lock_seconds, "ttl": now + ttl_seconds},
                ConditionExpression="attribute_not_exists(pk) OR #ttl < :now OR (#state = :inp AND lockedUntil < :now)",
                ExpressionAttributeNames={"#ttl": "ttl", "#state": "state"},
                ExpressionAttributeValues={":now": now, ":inp": self.IN_PROGRESS},
            )
            return None
        except ClientError as err:
            if not _condition_failed(err):
                raise
        item = self._table.get_item(Key={"pk": pk}, ConsistentRead=True).get("Item") or {}
        if item.get("fingerprint") != fingerprint:
            raise IdempotencyMismatch("Idempotency-Key was already used for a different request")
        if item.get("state") == self.COMPLETED:
            return json.loads(item["response"])
        raise IdempotencyInProgress("A request with this Idempotency-Key is still in progress")

    def complete(self, scope: str, key: str, response: dict[str, Any]) -> None:
        self._table.update_item(
            Key={"pk": f"{scope}#{key}"},
            UpdateExpression="SET #state = :done, #response = :response",
            ExpressionAttributeNames={"#state": "state", "#response": "response"},
            ExpressionAttributeValues={":done": self.COMPLETED, ":response": json.dumps(response)},
        )

    def release(self, scope: str, key: str) -> None:
        self._table.delete_item(Key={"pk": f"{scope}#{key}"})

