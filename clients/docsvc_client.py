"""Internal SDK for first-party clients: one call hides the pre-signed choreography
(initiate → direct S3 POST per file → wait for the pipeline)."""
from __future__ import annotations

import mimetypes
import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests

TERMINAL = frozenset({"STORED", "REJECTED", "INFECTED", "SCAN_FAILED", "FAILED"})


class ClientCredentials:
    """OAuth2 client-credentials token provider with caching (Cognito token endpoint)."""

    def __init__(self, token_url: str, client_id: str, client_secret: str,
                 scopes: Iterable[str] = ("docs/read", "docs/presign")) -> None:
        self._url, self._id, self._secret, self._scopes = token_url, client_id, client_secret, tuple(scopes)
        self._token: str | None = None
        self._refresh_at = 0.0

    def __call__(self) -> str:
        if self._token is None or time.monotonic() >= self._refresh_at:
            response = requests.post(self._url, auth=(self._id, self._secret), timeout=10,
                                     data={"grant_type": "client_credentials", "scope": " ".join(self._scopes)})
            response.raise_for_status()
            body = response.json()
            self._token, self._refresh_at = body["access_token"], time.monotonic() + body["expires_in"] - 60
        return self._token


class DocumentServiceClient:
    def __init__(self, api_url: str, token: Callable[[], str], *, parallel_uploads: int = 16) -> None:
        self._api, self._token, self._parallel = api_url.rstrip("/"), token, parallel_uploads
        self._http = requests.Session()

    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token()}"}

    def upload(self, files: Iterable[str | Path], *, client_reference: str | None = None,
               wait_seconds: float = 120.0) -> list[dict[str, Any]]:
        """Upload up to 100 files as one batch. Returns one result per input file, in order."""
        paths = [Path(f) for f in files]
        manifest = [{"fileName": p.name, "contentType": mimetypes.guess_type(p.name)[0], "size": p.stat().st_size}
                    for p in paths]
        response = self._http.post(f"{self._api}/v1/uploads", json={"files": manifest,
                                                                    "clientReference": client_reference},
                                   headers={**self._auth(), "Idempotency-Key": str(uuid.uuid4())}, timeout=30)
        if response.status_code not in (201, 207, 422):
            response.raise_for_status()
        batch = response.json()
        results = {d["index"]: d for d in batch["documents"]}
        accepted = [d for d in batch["documents"] if "upload" in d]

        with ThreadPoolExecutor(max_workers=self._parallel) as pool:
            errors = list(pool.map(lambda d: self._send(paths[d["index"]], d["upload"]), accepted))
        uploaded = set()
        for doc, error in zip(accepted, errors):
            if error:
                results[doc["index"]] = {**doc, "status": "UPLOAD_FAILED",
                                         "error": {"code": "UPLOAD_FAILED", "message": error}}
            else:
                uploaded.add(doc["documentId"])
        if uploaded and wait_seconds > 0:
            final = {d["documentId"]: d for d in self._wait(batch["batchId"], uploaded, wait_seconds)}
            for index, doc in results.items():
                if doc.get("documentId") in uploaded and doc["documentId"] in final:
                    results[index] = {**final[doc["documentId"]], "index": index}
        for doc in results.values():
            doc.pop("upload", None)
        return [results[i] for i in sorted(results)]

    @staticmethod
    def _send(path: Path, upload: dict[str, Any]) -> str | None:
        error = "upload failed"
        for attempt in range(3):
            try:
                with path.open("rb") as handle:
                    response = requests.post(upload["url"], data=upload["fields"],
                                             files={"file": (path.name, handle)}, timeout=300)
                if response.status_code < 300:
                    return None
                error = f"S3 responded HTTP {response.status_code}"
                if response.status_code < 500:
                    return error  # expired URL or policy violation: retrying will not help
            except requests.RequestException as exc:
                error = str(exc)
            time.sleep(2 ** attempt)
        return error

    def _wait(self, batch_id: str, document_ids: set[str], timeout: float) -> list[dict[str, Any]]:
        deadline, delay = time.monotonic() + timeout, 1.0
        while True:
            response = self._http.get(f"{self._api}/v1/batches/{batch_id}", headers=self._auth(), timeout=15)
            response.raise_for_status()
            documents = response.json()["documents"]
            pending = [d for d in documents if d["documentId"] in document_ids and d["status"] not in TERMINAL]
            if not pending or time.monotonic() + delay > deadline:
                return documents
            time.sleep(delay)
            delay = min(delay * 1.5, 10.0)

