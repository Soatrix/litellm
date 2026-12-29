"""Offline tests for the queue boundary and provider transport."""
import asyncio
import email.utils
import math
import os
import time

import httpx

from litellm.llms.custom_httpx import request_queue as rq


async def exercise(app, path="/v1/messages", disconnect=False):
    sent = []
    incoming = [{"type": "http.request", "body": b"{}"}]

    async def receive():
        if incoming:
            return incoming.pop()
        await asyncio.sleep(0.05 if disconnect else 60)
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": path, "headers": []}
    await asyncio.wait_for(rq.QueueMiddleware(app)(scope, receive, send), 15)
    return sent


async def main():
    os.environ.update(LITELLM_QUEUE_PER_MINUTE="6000", LITELLM_QUEUE_HOSTS="fake")
    os.environ.pop("LITELLM_QUEUE_MAX_WAIT", None)
    rq.get_queue.cache_clear()
    queue = rq.get_queue()
    assert math.isinf(queue.deadline())
    assert rq.stated_wait({"retry-after": "720"}, b"") == 720
    date = email.utils.formatdate(time.time() + 600, usegmt=True)
    assert 598 < rq.stated_wait({"retry-after": date}, b"") <= 601
    assert rq.stated_wait({"retry-after": "invalid"}, b"try again in 9s") == 9
    calls = []

    def provider(request):
        calls.append(time.monotonic())
        if len(calls) <= 5:
            return httpx.Response(429, headers={"Retry-After": "0.05"}, text="busy")
        return httpx.Response(200, text="ok")

    async def post(model, handler):
        async with httpx.AsyncClient(transport=rq.QueueTransport(httpx.MockTransport(handler), queue)) as client:
            return await client.post("http://fake/completions", json={"model": model})

    async def reply(send, status, body):
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": body})

    async def router(scope, receive, send):
        assert (await receive())["body"] == b"{}"
        for model in ["primary", "fallback"]:
            response = await post(model, provider)
            if response.status_code != 429:
                break
        await reply(send, response.status_code, response.content)

    sent = await exercise(router)
    assert len(calls) == 6 and sent[0]["status"] == 200 and sent[1]["body"] == b"ok", sent
    assert calls[1] - calls[0] >= 0.045
    calls.clear()
    assert (await post("direct", provider)).status_code == 200 and len(calls) == 6
    permanent = await post("bad", lambda _: httpx.Response(429, text="insufficient_quota"))
    assert permanent.status_code == 429 and permanent.text == "insufficient_quota"

    for path in ("/messages", "/v1/responses", "/v1/chat/completions"):
        seen = []

        async def lost_context(scope, receive, send):
            seen.append(True)
            if len(seen) == 1:
                await reply(send, 429, b"Too Many Requests: x is refused by the provider or the queue is full")
            else:
                await reply(send, 200, b"ok")

        assert (await exercise(lost_context, path))[0]["status"] == 200 and len(seen) == 2

    for status, body in [(401, b"unauthorized"), (400, b"invalid"), (429, b"Too Many Requests: billing limit")]:
        async def error(scope, receive, send):
            await reply(send, status, body)
        result = await exercise(error)
        assert result[0]["status"] == status and result[1]["body"] == body

    async def busy(scope, receive, send):
        await reply(send, 429, b"RouterRateLimitError: No deployments available")

    assert await exercise(busy, disconnect=True) == []
    queue.max_wait = 0.01
    assert b"waited too long" in (await exercise(busy))[1]["body"]
    assert not queue.waiting
    print("ok: sustained saturation, transport recovery, lost context, permanent errors, cancellation, bounded mode")


asyncio.run(main())
