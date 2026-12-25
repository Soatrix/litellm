import asyncio
import json
import time

import httpx

from litellm.llms.custom_httpx import request_queue as rq
from litellm.llms.openai.common_utils import BaseOpenAILLM

rq.KEY_LIMIT_WAIT = 0.1
OK = httpx.Response(200, json={})
SCOPE = {"type": "http", "method": "POST", "path": "/v1/messages", "headers": []}


def queue(per_minute: float = 6000, max_wait: float = 5) -> rq.RequestQueue:
    return rq.RequestQueue(per_minute, max_wait, frozenset({"nvidia"}))


async def post(q: rq.RequestQueue, answer, model: str = "m", host: str = "nvidia") -> httpx.Response:
    async with httpx.AsyncClient(transport=rq.QueueTransport(httpx.MockTransport(answer), q)) as client:
        return await client.post(f"http://{host}/v1/chat/completions", json={"model": model})


async def sends_are_spaced_and_sessions_take_turns() -> None:
    q, order = queue(per_minute=600), []

    async def one(session: str) -> None:
        rq.CURRENT.set(rq.Entry(session, time.monotonic() + 5))
        await post(q, lambda _r: order.append((session, time.monotonic())) or OK)

    await asyncio.gather(*(one(s) for s in ("busy", "busy", "busy", "quiet")))
    gaps = [b[1] - a[1] for a, b in zip(order, order[1:])]
    assert min(gaps) > 0.08, gaps
    assert "quiet" in [s for s, _ in order[:2]], order


async def a_refused_send_waits_and_is_sent_again() -> None:
    q, seen = queue(), []

    def answer(_r: httpx.Request) -> httpx.Response:
        seen.append(time.monotonic())
        return httpx.Response(429, headers={"retry-after": "1"}) if len(seen) == 1 else OK

    assert (await post(q, answer)).status_code == 200
    assert len(seen) == 2 and seen[1] - seen[0] >= 1, seen


async def a_model_that_keeps_refusing_is_left_alone() -> None:
    q, seen = queue(), []

    def answer(_r: httpx.Request) -> httpx.Response:
        seen.append(1)
        return httpx.Response(429, headers={"retry-after": "1"})

    first = await post(q, answer)
    second = await post(q, answer)
    assert (first.status_code, second.status_code, len(seen)) == (429, 429, 2)
    assert first.headers["x-should-retry"] == "false"
    assert (await post(q, lambda _r: OK, model="other")).status_code == 200


async def other_hosts_are_not_queued() -> None:
    q = queue(per_minute=1)
    started = time.monotonic()
    for _ in range(3):
        await post(q, lambda _r: OK, host="elsewhere")
    assert time.monotonic() - started < 2


async def through_middleware(app, stay: bool = True) -> list:
    sent, first = [], [{"type": "http.request", "body": b'{"a": 1}'}]

    async def receive() -> dict:
        if first:
            return first.pop()
        await asyncio.sleep(60 if stay else 0.2)
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    await asyncio.wait_for(rq.QueueMiddleware(app)(dict(SCOPE), receive, send), 5)
    return sent


async def reply(send, status: int, body: dict) -> None:
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": json.dumps(body).encode()})


async def a_key_over_its_limit_waits() -> None:
    bodies = []

    async def app(_scope, receive, send) -> None:
        bodies.append((await receive())["body"])
        over = {"error": "Rate limit exceeded for api_key: x. Limit type: requests."}
        await reply(send, 429 if len(bodies) < 3 else 200, over)

    sent = await through_middleware(app)
    assert [m["status"] for m in sent if "status" in m] == [200], sent
    assert bodies == [b'{"a": 1}'] * 3


async def other_429s_pass_unchanged() -> None:
    async def app(_scope, _receive, send) -> None:
        await reply(send, 429, {"error": "Budget has been exceeded"})

    sent = await through_middleware(app)
    assert sent[0]["status"] == 429 and b"Budget" in sent[1]["body"]


async def a_client_that_leaves_gives_up_its_place() -> None:
    stopped = []

    async def app(_scope, _receive, _send) -> None:
        try:
            await asyncio.sleep(60)
        finally:
            stopped.append(True)

    assert await through_middleware(app, stay=False) == [] and stopped


async def main() -> None:
    assert rq.with_queue(None) is None, "the queue must be off without its setting"
    rq.get_queue = queue
    for test in (
        sends_are_spaced_and_sessions_take_turns,
        a_refused_send_waits_and_is_sent_again,
        a_model_that_keeps_refusing_is_left_alone,
        other_hosts_are_not_queued,
        a_key_over_its_limit_waits,
        other_429s_pass_unchanged,
        a_client_that_leaves_gives_up_its_place,
    ):
        await test()
        print("ok", test.__name__)
    assert isinstance(BaseOpenAILLM._get_async_http_client()._transport, rq.QueueTransport)


asyncio.run(main())
