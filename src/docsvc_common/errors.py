from enum import StrEnum


class ErrorCode(StrEnum):
    INVALID_FILENAME = "INVALID_FILENAME"
    TYPE_NOT_ALLOWED = "TYPE_NOT_ALLOWED"
    CONTENT_TYPE_MISMATCH = "CONTENT_TYPE_MISMATCH"
    CONTENT_MISMATCH = "CONTENT_MISMATCH"
    EMPTY_FILE = "EMPTY_FILE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    SIZE_MISMATCH = "SIZE_MISMATCH"
    ENCRYPTED_NOT_ALLOWED = "ENCRYPTED_NOT_ALLOWED"
    ACTIVE_CONTENT_NOT_ALLOWED = "ACTIVE_CONTENT_NOT_ALLOWED"
    MACROS_NOT_ALLOWED = "MACROS_NOT_ALLOWED"
    ARCHIVE_LIMITS_EXCEEDED = "ARCHIVE_LIMITS_EXCEEDED"
    CORRUPT_FILE = "CORRUPT_FILE"
    MALWARE_DETECTED = "MALWARE_DETECTED"
    SCAN_FAILED = "SCAN_FAILED"
    UPLOAD_FAILED = "UPLOAD_FAILED"
    PROCESSING_FAILED = "PROCESSING_FAILED"


class DocumentRejected(Exception):
    """A document failed validation; the message is safe to return to clients."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code.value, "message": self.message}


class StateConflict(Exception):
    """Conditional state transition failed (document not in an expected state)."""


class IdempotencyInProgress(Exception):
    pass


class IdempotencyMismatch(Exception):
    pass


class PolicyUnavailable(Exception):
    pass

