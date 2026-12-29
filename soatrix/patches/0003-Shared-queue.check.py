import asyncio
import math
import httpx
import os
import sqlite3
import tempfile
import time

from litellm.llms.custom_httpx import request_queue as rq
from litellm.llms.custom_httpx.queue_store import Reservation, Store, LEASE


async def main(path):
    os.environ.update(LITELLM_QUEUE_DB=path, LITELLM_QUEUE_PER_MINUTE="600")
    rq.get_queue.cache_clear()
    a, b = rq.get_queue().store, Store(path)
    headers = {b"x-soatrix-request-id": "request-one", b"authorization": "private-key"}
    scope = {"path": "/v1/messages"}

    def request(body=b"secret body"):
        return Reservation.from_request(headers, scope, body)

    original = request()
    assert a.claim(original)
    assert not b.claim(request())
    with sqlite3.connect(path) as db:
        db.execute("UPDATE requests SET expires=?", (time.time() - LEASE,))
    assert not b.claim(request(b"changed"))
    resumed = request()
    assert b.claim(resumed) and resumed.position == original.position
    try:
        a.update(original)
        raise AssertionError("stale owner renewed")
    except RuntimeError:
        pass
    start = time.monotonic()
    assert await b.acquire("session", "model", math.inf, 0.1, resumed)
    assert await a.acquire("second", "model", math.inf, 0.1, None)
    assert time.monotonic() - start >= 0.095
    with sqlite3.connect(path) as db:
        db.execute("UPDATE requests SET expires=?", (time.time() - LEASE,))
    assert not Store(path).claim(request()), "uncertain send must never be replayed"
    b.pause("model", 20)
    assert not await a.acquire("session", "model", time.monotonic() + 0.15, 0.1, None)
    pending = asyncio.create_task(b.acquire("session", "model", math.inf, 0.1, None))
    await asyncio.sleep(0.05)
    pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)
    with sqlite3.connect(path) as db:
        assert not db.execute("SELECT * FROM waiting").fetchall()
        data = " ".join(db.iterdump())
        assert all(s not in data for s in ("private-key", "secret body", "request-one"))
    seen = []
    incoming = []
    sent = []
    scope.update(type="http", method="POST", headers=[(b"x-soatrix-request-id", b"new-id"), (b"authorization", b"secret")])

    async def receive():
        if incoming:
            return incoming.pop()
        await asyncio.sleep(30)
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    async def app(scope, receive, send):
        seen.append(True)
        transport = rq.QueueTransport(httpx.MockTransport(lambda _: httpx.Response(200)), a_queue)
        async with httpx.AsyncClient(transport=transport) as client:
            response = await client.post("https://integrate.api.nvidia.com/test", json={"model": "available"})
        await send({"type": "http.response.start", "status": response.status_code, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    a_queue = rq.get_queue()
    for expected in (200, 409):
        incoming.append({"type": "http.request", "body": b"new"})
        await asyncio.wait_for(rq.QueueMiddleware(app)(dict(scope), receive, send), 5)
        assert sent[-2]["status"] == expected
    assert len(seen) == 1
    print("ok: shared pacing, cancellation, restart, stale owner, uncertain send, data minimisation")


with tempfile.TemporaryDirectory() as folder:
    asyncio.run(main(os.path.join(folder, "queue.db")))
