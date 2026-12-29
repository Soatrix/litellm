"""Test two mounted transports, provider cooldown, replay and uncertain execution."""
import asyncio
import json
import os
import time

import httpx
from litellm.llms.custom_httpx import request_queue as rq

def config(model):
    return {"free_only": True, "rpm": 6000, "models": {model: {"context": 4096, "output": 100}}}

os.environ.update(LITELLM_QUEUE_PER_MINUTE="30", LITELLM_QUEUE_PROVIDERS=json.dumps({
    "primary": config("one"), "backup": config("two")
}))
rq.get_queue.cache_clear()

async def run():
    seen = []

    async def serve(request):
        seen.append(request.url.host)
        if request.url.host == "primary":
            return httpx.Response(429, headers={"retry-after": "1"}, json={"error": "busy"})
        return httpx.Response(200, json={"ok": True})

    async with rq.client_class()(transport=httpx.MockTransport(serve),
                                 mounts={"https://backup": httpx.MockTransport(serve)}) as client:
        async def send(host, model):
            return (await client.post(f"https://{host}/v1/chat/completions",
                                      json={"model": model, "messages": []})).status_code

        entry = rq.Entry("first", time.monotonic() + 10)
        rq.CURRENT.set(entry)
        assert await send("unknown", "one") == 400
        assert await send("primary", "paid") == 400
        entry.expects_tools = True
        assert await send("backup", "two") == 400
        entry.expects_tools = False
        assert not seen
        assert await send("primary", "one") == 429
        assert await send("primary", "one") == 429
        assert rq.QueueMiddleware.wait_before_retry(entry, b"busy") >= 1
        assert await send("backup", "two") == 200
        assert await send("backup", "two") == 409
        assert rq.QueueMiddleware.wait_before_retry(entry, b"busy") is None
        rq.CURRENT.set(rq.Entry("next", time.monotonic() + 10))
        assert await send("primary", "one") == 429
        assert seen == ["primary", "backup"], seen

    async def lost(request):
        raise httpx.ReadTimeout("upstream response lost")

    await asyncio.sleep(.1)
    async with rq.client_class()(transport=httpx.MockTransport(lost)) as client:
        try:
            await send("backup", "two")
        except httpx.ReadTimeout:
            pass
        else:
            raise AssertionError("expected a timeout")
        assert await send("backup", "two") == 409
        assert rq.QueueMiddleware.wait_before_retry(rq.CURRENT.get(), b"too many requests") is None

async def recovery():
    rq.get_queue.cache_clear()
    calls, sent = [], []

    async def respond(request):
        calls.append(request.url.host)
        if len(calls) <= 2:
            return httpx.Response(429, headers={"x-ratelimit-reset": "1s"}, text="daily limit")
        return httpx.Response(200, text="recovered")

    async def router(scope, receive, send):
        assert (await receive())["body"] == b"{}"
        async with rq.client_class()(transport=httpx.MockTransport(respond)) as client:
            for host, model in (("primary", "one"), ("backup", "two"), ("backup", "unsupported")):
                res = await client.post(f"https://{host}/chat/completions", json={"model": model, "messages": []})
                if res.status_code != 429:
                    break
        await send({"type": "http.response.start", "status": res.status_code})
        await send({"type": "http.response.body", "body": res.content})

    initial = [{"type": "http.request", "body": b"{}"}]

    async def receive():
        if initial:
            return initial.pop()
        await asyncio.Event().wait()

    async def send(event):
        sent.append(event)

    scope = {"method": "POST", "type": "http", "path": "/v1/messages", "headers": []}
    await asyncio.wait_for(rq.QueueMiddleware(router)(scope, receive, send), 8)
    assert calls == ["primary", "backup", "primary"], calls
    assert len(sent) == 2 and sent[0]["status"] == 200 and sent[1]["body"] == b"recovered", sent


asyncio.run(run())
asyncio.run(recovery())
