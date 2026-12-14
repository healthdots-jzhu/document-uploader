from pathlib import Path

import pytest

from docsvc_common.policy import DocumentTypePolicy


@pytest.fixture(scope="session")
def policy() -> DocumentTypePolicy:
    path = Path(__file__).resolve().parents[1] / "config" / "document-types.json"
    return DocumentTypePolicy.model_validate_json(path.read_text())

