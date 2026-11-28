"""Pure-ASGI audit middleware (no buffering, so streamed responses are unaffected).

Records every state-changing request — and every refused read — after the response starts:
who (from the authenticated caller), what (the route *template*, e.g. ``POST /jobs/{job_id}/cancel``),
which object (path parameters), outcome and status. Request bodies are never read.
Sign-in attempts are recorded by the login route itself, with more detail."""

from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rendergrid.security import audit

PREFIX = "/api/v1"
SAFE = {"GET", "HEAD", "OPTIONS"}
SKIP = {"/auth/login"}


def outcome(status: int) -> str:
    if status < 400:
        return "ok"
    if status in (401, 403):
        return "denied"
    if status == 429:
        return "limited"
    return "failed" if status < 500 else "error"


class AuditMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = {"code": 500}

        async def capture(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            await self._record(scope, status["code"])

    async def _record(self, scope: Scope, code: int) -> None:
        method = scope["method"]
        if method in SAFE and code != 403:
            return
        route = scope.get("route")
        path = getattr(route, "path", None) or scope.get("path", "")
        path = path[len(PREFIX):] if path.startswith(PREFIX) else path
        if path in SKIP or not scope.get("path", "").startswith(PREFIX):
            return
        caller = scope.get("state", {}).get("caller")
        params = scope.get("path_params") or {}
        client = scope.get("client")
        await run_in_threadpool(
            audit.record, f"{method} {path}", outcome(code),
            user_id=getattr(caller, "user_id", None), username=getattr(caller, "username", ""),
            target=",".join(f"{k}={v}" for k, v in params.items()), status_code=code,
            ip=client[0] if client else "", via=getattr(caller, "via", None))
