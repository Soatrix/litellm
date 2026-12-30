"""Simulate independent workers, aliases, a slow response, and failover."""
import asyncio
import json
import os
import tempfile

import httpx
from litellm.llms.custom_httpx import request_queue as rq

RULE = {"context": 4096, "output": 128}
POLICY = {"free_only": True, "rpm": 60000, "max_inflight": 1, "models": {"one": RULE, "two": RULE}}


class Slow(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"ok"


async def check():
    for invalid in (True, -1, 0, 1025, "3"):
        try:
            rq.read_policy(json.dumps({"primary": {**POLICY, "max_inflight": invalid}}))
        except ValueError:
            continue
        raise AssertionError("bad limit")
    gate = rq.Ledger(None)
    release = gate.try_slot("primary", 1)
    assert gate.try_slot("primary", 1) is None
    stream = rq.SlotStream(Slow(), release)
    await stream.aclose()
    await stream.aclose()
    again = gate.try_slot("primary", 1)
    assert again
    again()

    with tempfile.TemporaryDirectory() as d:
        os.environ.update(LITELLM_QUEUE_PER_MINUTE="30", LITELLM_QUEUE_DB=d + "/q.db",
                          LITELLM_QUEUE_PROVIDERS=json.dumps({"primary": POLICY, "backup": POLICY}))
        seen = []

        async def serve(req):
            seen.append(req.url.host)
            return httpx.Response(200, stream=Slow())

        async def post(client, host, model):
            request = client.build_request("POST", f"https://{host}/v1/chat/completions",
                                           json={"model": model, "messages": []})
            return await client.send(request, stream=True)

        rq.get_queue.cache_clear()
        async with rq.client_class()(transport=httpx.MockTransport(serve)) as first:
            a = await post(first, "primary", "one")
            assert a.status_code == 200
            await asyncio.sleep(0.02)
            rq.get_queue.cache_clear()
            async with rq.client_class()(transport=httpx.MockTransport(serve)) as second:
                entry = rq.Entry("next", rq.time.monotonic() + 5)
                rq.CURRENT.set(entry)
                blocked = await post(second, "primary", "two")
                assert blocked.status_code == 429 and entry.retry_at
                await blocked.aclose()
                b = await post(second, "backup", "two")
                assert b.status_code == 200 and seen == ["primary", "backup"]
                await b.aclose()
                await a.aclose()
                rq.CURRENT.set(None)
                c = await post(second, "primary", "two")
                assert c.status_code == 200
                assert await c.aread() == b"ok"
                await c.aclose()
                await asyncio.sleep(0.02)
                started = asyncio.Event()

                async def hang(req):
                    started.set()
                    await asyncio.Event().wait()

                async with rq.client_class()(transport=httpx.MockTransport(hang)) as third:
                    task = asyncio.create_task(post(third, "primary", "one"))
                    await asyncio.wait_for(started.wait(), 3)
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    else:
                        raise AssertionError("cancellation lost")
                release = rq.get_queue().ledger.try_slot("primary", 1)
                assert release
                release()


asyncio.run(check())
