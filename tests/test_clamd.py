import socketserver
import struct
import threading

import pytest

from scanner.clamd import ClamdClient, parse_reply

EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


def _recv_exact(sock, size: int) -> bytes:
    data = b""
    while len(data) < size:
        data += sock.recv(size - len(data))
    return data


class FakeClamd(socketserver.BaseRequestHandler):
    def handle(self):
        command = b""
        while not command.endswith(b"\0"):
            command += self.request.recv(1)
        if command == b"zINSTREAM\0":
            data = bytearray()
            while (size := struct.unpack("!L", _recv_exact(self.request, 4))[0]) != 0:
                data += _recv_exact(self.request, size)
            reply = b"stream: Eicar-Test-Signature FOUND" if EICAR in data else b"stream: OK"
        elif command == b"zPING\0":
            reply = b"PONG"
        else:
            reply = b"UNKNOWN COMMAND ERROR"
        self.request.sendall(reply + b"\0")


@pytest.fixture
def clamd_client():
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeClamd)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield ClamdClient("127.0.0.1", server.server_address[1], timeout=5, chunk_size=7)
    server.shutdown()
    server.server_close()


def test_instream_framing(clamd_client):
    assert clamd_client.ping()
    assert clamd_client.scan_stream([b"hello world"]).verdict == "CLEAN"
    result = clamd_client.scan_stream([b"prefix", EICAR[:10], EICAR[10:]])  # split across frames
    assert (result.verdict, result.signature) == ("INFECTED", "Eicar-Test-Signature")


@pytest.mark.parametrize("reply, verdict", [
    ("stream: OK", "CLEAN"),
    ("stream: Win.Test.EICAR_HDB-1 FOUND", "INFECTED"),
    ("stream: Heuristics.Limits.Exceeded.MaxScanSize FOUND", "ERROR"),
    ("INSTREAM size limit exceeded. ERROR", "ERROR"),
])
def test_parse_reply(reply, verdict):
    assert parse_reply(reply).verdict == verdict

