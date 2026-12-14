import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from docsvc_common.auth import Principal
from docsvc_common.errors import StateConflict
from docsvc_common.models import Channel, DocumentRecord, Status
from docsvc_common.repository import DocumentRepository
from docsvc_common.util import new_id, utc_now


@pytest.fixture
def repository(monkeypatch):
    for name, value in {"AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x",
                        "AWS_DEFAULT_REGION": "eu-west-1"}.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="eu-west-1")
        ddb.create_table(
            TableName="documents", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "documentId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "documentId", "AttributeType": "S"},
                                  {"AttributeName": "batchId", "AttributeType": "S"}],
            GlobalSecondaryIndexes=[{"IndexName": "ByBatch",
                                     "KeySchema": [{"AttributeName": "batchId", "KeyType": "HASH"}],
                                     "Projection": {"ProjectionType": "ALL"}}],
        )
        yield DocumentRepository("documents", resource=ddb)


def _record(**attrs) -> DocumentRecord:
    principal = Principal(owner_id="user-1", client_id="client", tenant_id=None, scopes=frozenset())
    return DocumentRecord.new(principal=principal, batch_id="B1", document_id=new_id(),
                              channel=Channel.MULTIPART_POST, file_name="a.pdf", now=utc_now(), **attrs)


def test_state_machine_transitions(repository):
    record = _record(type_id="pdf", declared_size=10)
    repository.create_many([record])
    updated = repository.transition(record.document_id, expected=[Status.PENDING_UPLOAD], new=Status.UPLOADED,
                                    set_attrs={"sizeBytes": 10})
    assert updated.status is Status.UPLOADED and updated.size_bytes == 10
    with pytest.raises(StateConflict):
        repository.transition(record.document_id, expected=[Status.PENDING_UPLOAD], new=Status.UPLOADED)
    assert [r.document_id for r in repository.list_batch("B1")] == [record.document_id]


def test_create_many_is_atomic(repository):
    existing = _record()
    repository.create_many([existing])
    with pytest.raises(ClientError):
        repository.create_many([_record(), existing])
    assert len(repository.list_batch("B1")) == 1

