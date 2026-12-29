"""Exercise shared limits without network access or sleeps."""
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor

from litellm.llms.custom_httpx.provider_policy import Ledger, Ineligible, demand, exhausted, read_policy, reset_seconds

rule = {"context": 512, "output": 32, "input_units": 10000, "output_units": 20000}
cfg = {"free_only": True, "rpm": 60, "units_per_day": 4, "models": {"m": rule}}
policy = read_policy(json.dumps({"primary": cfg}))["primary"]
body = {"model": "m", "messages": [], "max_tokens": 32}
cost = demand("primary", policy, body, 100)
assert cost.tokens == 132 and cost.units == 2
for change in ({"model": "unknown"}, {"tools": [{"type": "function"}]}, {"max_tokens": 500},
               {"plugins": ["search"]}, {"max_tokens": None}, {"n": 2},
               {"messages": [{"content": [{"type": "image_url"}]}]}):
    try:
        demand("primary", policy, {**body, **change}, 100)
    except Ineligible:
        continue
    raise AssertionError(change)

for host, invalid in (("openrouter.ai", cfg), ("primary", {**cfg, "free_only": False}),
                      ("primary", {**cfg, "rpm": 0}), ("primary", {**cfg, "unknown": 1})):
    try:
        read_policy(json.dumps({host: invalid}))
    except ValueError:
        continue
    raise AssertionError(host)

assert reset_seconds("1m2.5s", 0) == 62.5
assert reset_seconds("1700000001000", 1700000000) == 1
assert exhausted({"x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "250ms"}, 0) == .25
with tempfile.TemporaryDirectory() as d:
    a, b = Ledger(d + "/queue.db"), Ledger(d + "/queue.db")

    def reserve(db, now=100, host="primary", settings=policy):
        return db.reserve(host, settings, "m", cost, now)[0]

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(reserve, (a, b))) == [0, 1]
    assert reserve(b, 101) == 0
    assert reserve(a, 102) == 86400 - 102
    assert reserve(a, 102, "backup") == 0
    assert reserve(b, 103, "backup", {**policy, "tpm": 180}) == 59
    assert reserve(b, 86400) == 0
