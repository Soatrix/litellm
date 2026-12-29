"""A routed send must yield on the first refusal even without an ASGI context."""
import asyncio
import os
import tempfile
import time

import httpx
from litellm.llms.custom_httpx import request_queue as rq


async def run(db):
    os.environ.update(LITELLM_QUEUE_PER_MINUTE="6000", LITELLM_QUEUE_HOSTS="primary", LITELLM_QUEUE_DB=db)
    os.environ.pop("LITELLM_QUEUE_PROVIDERS", None)
    rq.get_queue.cache_clear()
    calls = []

    async def provider(request):
        calls.append(request.url.host)
        if request.url.host == "primary":
            return httpx.Response(429, headers={"retry-after": "90"}, text="Too Many Requests")
        return httpx.Response(200, text="fallback answered")

    async def route():
        async with httpx.AsyncClient(transport=rq.with_queue(httpx.MockTransport(provider))) as client:
            for host in ("primary", "primary", "backup"):
                result = await client.post(f"https://{host}/v1/chat/completions", json={"model": "one"})
                if result.status_code == 200:
                    return result.text
                assert result.status_code == 429 and result.headers["x-should-retry"] == "false"
        raise AssertionError("no fallback")

    assert await asyncio.wait_for(route(), 3) == "fallback answered"
    assert calls == ["primary", "backup"], calls
    if db:
        rq.get_queue.cache_clear()
    entry = rq.Entry("next", time.monotonic() + 30)
    rq.CURRENT.set(entry)
    assert await asyncio.wait_for(route(), 3) == "fallback answered"
    assert calls == ["primary", "backup", "backup"], calls
    assert rq.QueueMiddleware.wait_before_retry(entry, b"busy") > 60

    rq.get_queue.cache_clear()
    os.environ["LITELLM_QUEUE_DB"] = ""
    calls.clear()
    entry = rq.Entry("active", time.monotonic() + 30)
    rq.CURRENT.set(entry)
    assert await asyncio.wait_for(route(), 3) == "fallback answered"
    assert calls == ["primary", "backup"] and entry.retry_at > time.monotonic() + 60


asyncio.run(run(""))
with tempfile.TemporaryDirectory() as temp:
    asyncio.run(run(temp + "/queue.db"))
