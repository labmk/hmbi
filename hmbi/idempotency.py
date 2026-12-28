"""`Idempotency-Key` on every §13 action (HMbi declares `sync`)
(hmkit contract/spec.md §16 Writes, hmbi/carried.py).

A phone's outbox sends each operation with a client UUID. The answer is kept
under `(person, key)` for 30 days, and a repeat gets it back without the action
running again: a retried New event makes one event. The same key with
another method, path or body is 409 and runs nothing; a 5xx is not kept, so
the retry runs. Without the header nothing changes, as the web sends none.

A middleware rather than a wrapper per route: the actions live in two routers
(views, sync) and are named by method and path in the views document, which is
exactly what this matches on. The person is the token's, by `hmc_sub`, never
made here; a request with none goes on to the route, which answers 401 or 403.
Copied from hmedia's backend/app/idempotency.py; HMbi has no bin.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request

from sqlalchemy import select

from hmbi.database import get_session
from hmbi.models import IdempotentOp, User
from hmbi.timeutil import utcnow

# The views document's action paths (hmbi/api/views.py, hmbi/api/sync.py).
ACTIONS = re.compile(r"^/api/hm/items/[^/]+(/[^/]+)?/?$")
WRITES = {"POST", "PUT", "PATCH", "DELETE"}
KEEP_DAYS = 30
KEPT = ("content-type", "etag", "location")


async def _person_id(scope, db) -> int | None:
    from hmbi.auth import hmc_claims
    claims = hmc_claims(Request(scope))
    if not claims or not claims.get("sub"):
        return None
    return (await db.execute(select(User.id).where(User.hmc_sub == claims["sub"]))).scalar()


def _json(status: int, error: str) -> tuple[int, list, bytes]:
    return status, [(b"content-type", b"application/json")], json.dumps({"error": error}).encode()


class IdempotencyMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in WRITES:
            return await self.app(scope, receive, send)
        op = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"idempotency-key"), None)
        if op is None or not ACTIONS.match(scope["path"]):
            return await self.app(scope, receive, send)
        if not (0 < len(op) <= 200 and op.isprintable()):
            return await self._send(send, *_json(400, "malformed Idempotency-Key"))

        raw = b""
        while True:
            msg = await receive()
            raw += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        asked = hashlib.sha256(b"\n".join((scope["method"].encode(), scope["path"].encode(),
                                           scope.get("query_string", b""), raw))).hexdigest()

        async with get_session() as db:
            person = await _person_id(scope, db)
            done = await db.get(IdempotentOp, (person, op)) if person is not None else None
        if done is not None:
            if done.request_sha != asked:
                return await self._send(send, *_json(409, "this Idempotency-Key was used for another request"))
            headers = [(k.encode(), v.encode()) for k, v in json.loads(done.headers).items()]
            return await self._send(send, done.status, headers, done.body)

        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}

        status, headers, body = 500, [], b""

        async def capture(msg):
            nonlocal status, headers, body
            if msg["type"] == "http.response.start":
                status, headers = msg["status"], list(msg.get("headers", []))
            elif msg["type"] == "http.response.body":
                body += msg.get("body", b"")

        await self.app(scope, replay, capture)
        if person is not None and status < 500:
            keep = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in headers
                    if k.decode("latin-1").lower() in KEPT}
            async with get_session() as db:
                await db.execute(delete(IdempotentOp).where(
                    IdempotentOp.at < utcnow() - timedelta(days=KEEP_DAYS)))
                db.add(IdempotentOp(person_id=person, op_id=op, request_sha=asked,
                                    status=status, headers=json.dumps(keep), body=body))
                try:
                    await db.commit()
                except IntegrityError:
                    # The same key raced in twice; the first answer stands.
                    await db.rollback()
        await self._send(send, status, headers, body)

    @staticmethod
    async def _send(send, status: int, headers: list, body: bytes) -> None:
        if not any(k.lower() == b"content-length" for k, _ in headers):
            headers = headers + [(b"content-length", str(len(body)).encode())]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
