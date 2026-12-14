from __future__ import annotations

from collections.abc import Callable

from fastapi import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class BodySizeLimitMiddleware:
    """Rejects oversized request bodies: immediately via Content-Length, and while
    streaming for chunked requests (so a client cannot fill the disk)."""

    def __init__(self, app: ASGIApp, limit: Callable[[], int], methods: tuple[str, ...] = ("POST", "PUT")):
        self.app, self.limit, self.methods = app, limit, methods

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in self.methods:
            await self.app(scope, receive, send)
            return
        limit = self.limit()
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await JSONResponse({"detail": f"Request body exceeds {limit} bytes"}, status_code=413)(scope, receive, send)
            return
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(status_code=413, detail=f"Request body exceeds {limit} bytes")
            return message

        await self.app(scope, limited_receive, send)

