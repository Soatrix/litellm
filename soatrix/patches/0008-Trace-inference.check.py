"""Trace transport and gateway outcomes without retaining user data."""
import asyncio
import os
import re
from unittest.mock import patch

from litellm.llms.custom_httpx import request_queue as rq


async def exercise(status, payload, mode="response"):
    os.environ.update(LITELLM_QUEUE_PER_MINUTE="30", LITELLM_QUEUE_MAX_WAIT="5")
    rq.get_queue.cache_clear()
    scope = {"type": "http", "method": "POST", "path": "/v1/messages",
             "headers": [(b"authorization", b"private-marker")]}
    events = []

    async def app(scope, receive, send):
        assert (await receive())["body"] == b"private-marker"
        if mode == "cancel":
            raise asyncio.CancelledError
        if mode == "exception":
            raise ValueError("private-marker")
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": payload})

    async def deliver(message):
        events.append(message)

    rq.get_queue()
    with patch.object(rq.LOG, "warning") as log:
        try:
            await rq.QueueMiddleware(app).handle(rq.get_queue(), scope, b"private-marker", asyncio.Event(), deliver)
        except asyncio.CancelledError:
            assert mode == "cancel"
        except ValueError:
            assert mode == "exception"
        else:
            assert mode == "response"
            assert events[0]["status"] == status
            if status != 429:
                assert events[1]["body"] == payload
        lines = [c.args[0] % c.args[1:] for c in log.call_args_list]
        assert all("private-marker" not in line for line in lines)
        if events and status >= 400:
            trace = dict(events[0]["headers"])[b"x-soatrix-trace-id"].decode()
            assert re.fullmatch("[0-9a-f]{32}", trace)
            assert any(trace in line and f"status={status}" in line for line in lines)
        return " ".join(lines)


async def main():
    entry = rq.Entry("private-marker", 10)
    request = rq.httpx.Request("POST", "https://example.invalid/private-marker")
    with patch.object(rq.LOG, "warning") as log:
        async def fake(req):
            return rq.httpx.Response(429, content=b"private-marker")
        async with rq.httpx.MockTransport(fake) as transport:
            result = await entry.transmit(transport, request)
            assert result.status_code == 429 and await result.aread() == b"private-marker"
        assert entry.attempts == 1
        line = log.call_args.args[0] % log.call_args.args[1:]
        assert "stage=provider status=429" in line and "private-marker" not in line
    for status in (401, 403, 404, 500, 524):
        assert "outcome=response" in await exercise(status, b"private-marker")
    assert "outcome=deadline" in await exercise(429, b"RouterRateLimitError try again in 150s private-marker")
    assert "outcome=permanent" in await exercise(429, b"billing private-marker")
    assert "outcome=cancelled" in await exercise(0, b"", "cancel")
    assert "outcome=exception" in await exercise(0, b"", "exception")
    assert not await exercise(200, b"private-marker")


asyncio.run(main())
