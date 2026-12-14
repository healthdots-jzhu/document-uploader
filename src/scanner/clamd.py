"""Minimal clamd client speaking the INSTREAM protocol (streams bytes; no local disk)."""
from __future__ import annotations

import socket
import struct
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal


class ClamdUnavailable(Exception):
    """Transient: clamd not reachable or connection dropped – the job should be retried."""


@dataclass(frozen=True)
class ScanResult:
    verdict: Literal["CLEAN", "INFECTED", "ERROR"]
    signature: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class ClamdVersion:
    engine: str
    signatures: str | None


def parse_reply(reply: str) -> ScanResult:
    """'stream: OK' | 'stream: <signature> FOUND' | '<message> ERROR'"""
    if reply.endswith("FOUND"):
        signature = reply.removeprefix("stream:").removesuffix("FOUND").strip()
        if signature.startswith("Heuristics.Limits.Exceeded"):
            return ScanResult("ERROR", signature, "Scan limits exceeded; content could not be fully scanned")
        return ScanResult("INFECTED", signature)
    if reply.endswith("OK"):
        return ScanResult("CLEAN")
    return ScanResult("ERROR", detail=reply)


def parse_version(reply: str) -> ClamdVersion:
    parts = reply.removeprefix("ClamAV ").split("/")  # "ClamAV 1.0.7/27498/<date>"
    return ClamdVersion(engine=parts[0], signatures=parts[1] if len(parts) > 1 else None)


def _read_reply(sock: socket.socket) -> str:
    buffer = bytearray()
    while not buffer.endswith(b"\0"):
        data = sock.recv(4096)
        if not data:
            break
        buffer += data
    return buffer.rstrip(b"\0").decode(errors="replace").strip()


class ClamdClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 3310, timeout: float = 600.0,
                 chunk_size: int = 1 << 20) -> None:
        self.host, self.port, self.timeout, self.chunk_size = host, port, timeout, chunk_size

    def _connect(self) -> socket.socket:
        try:
            return socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            raise ClamdUnavailable(str(exc)) from exc

    def _command(self, command: bytes) -> str:
        with self._connect() as sock:
            sock.sendall(b"z" + command + b"\0")
            return _read_reply(sock)

    def ping(self) -> bool:
        try:
            return self._command(b"PING") == "PONG"
        except (ClamdUnavailable, OSError):
            return False

    def wait_until_ready(self, timeout: float = 600) -> None:
        deadline = time.monotonic() + timeout
        while not self.ping():
            if time.monotonic() > deadline:
                raise ClamdUnavailable("clamd did not become ready")
            time.sleep(5)

    def version(self) -> ClamdVersion:
        return parse_version(self._command(b"VERSION"))

    def scan_stream(self, chunks: Iterable[bytes]) -> ScanResult:
        with self._connect() as sock:
            sock.sendall(b"zINSTREAM\0")
            try:
                for chunk in chunks:
                    for start in range(0, len(chunk), self.chunk_size):
                        piece = chunk[start : start + self.chunk_size]
                        sock.sendall(struct.pack("!L", len(piece)) + piece)
                sock.sendall(struct.pack("!L", 0))
            except (BrokenPipeError, ConnectionResetError):
                pass  # clamd closes early when a limit is hit; its reply explains why
            try:
                reply = _read_reply(sock)
            except OSError as exc:
                raise ClamdUnavailable(f"clamd connection failed: {exc}") from exc
        if not reply:
            raise ClamdUnavailable("empty reply from clamd")
        return parse_reply(reply)

