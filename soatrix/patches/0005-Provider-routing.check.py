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

asyncio.run(run())
