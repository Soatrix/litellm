"""A final router 429 can lack the exception name and HTTP status in the message."""
import asyncio
import json
import os
from unittest.mock import patch

from litellm.llms.custom_httpx import request_queue as rq

MESSAGE = ("No deployments available for selected model, Try again in 150 seconds. "
           "All deployments for selected model are in cooldown. Passed model=example. "
           "pre-call-checks=False, cooldown_list=['one', 'two']")
BODY = json.dumps({"error": {"message": MESSAGE}}).encode()


async def exercise(body, *, accepted=False, max_wait=0):
    os.environ.update(LITELLM_QUEUE_PER_MINUTE="30", LITELLM_QUEUE_MAX_WAIT=str(max_wait))
    rq.get_queue.cache_clear()
    sends, waits, calls = [], [], []

    async def sleep(delay):
        assert not sends
        waits.append(delay)

    async def app(scope, receive, send):
        calls.append((await receive())["body"])
        assert len(calls) <= 2
        rq.CURRENT.get().accepted = accepted
        await send({"type": "http.response.start", "status": 429 if len(calls) == 1 else 200, "headers": []})
        await send({"type": "http.response.body", "body": body if len(calls) == 1 else b"ok"})

    async def deliver(event):
        sends.append(event)

    queue = rq.get_queue()
    scope = {"type": "http", "method": "POST", "path": "/v1/messages", "headers": []}
    with patch.object(rq.asyncio, "sleep", sleep):
        await rq.QueueMiddleware(app).handle(queue, scope, b"{}", asyncio.Event(), deliver)
    assert len(sends) == 2 and calls == [b"{}"] * (len(waits) + 1)
    return waits, sends[0]["status"], sends[1]["body"]


async def main():
    assert await exercise(BODY) == ([150], 200, b"ok")
    assert await exercise(b"All deployments for selected model are in cooldown") == ([1], 200, b"ok")
    assert await exercise(b"No deployments available for selected model") == ([1], 200, b"ok")
    assert await exercise(BODY, accepted=True) == ([], 429, BODY)
    assert (await exercise(BODY, max_wait=10))[:2] == ([], 429)
    for error in (b"unknown model", b"invalid api key", BODY + b" billing hard limit"):
        assert await exercise(error) == ([], 429, error)


asyncio.run(main())
