# Soatrix's LiteLLM

We run an official LiteLLM release plus a few small patches of our own.

| File | What it does |
|---|---|
| `base.env` | The official release we build on, pinned by digest |
| `patches/` | Our changes, each with a check that fails without it |
| `patch.sh` | Opens the release's code with our patches applied, and saves your commits as patches |
| `check.py` | Checks a change against the rules below |
| `build.sh` | Builds the image, needs Docker |
| `smoke/run.py` | Tests the image the way agents use it, against a pretend NVIDIA and GlitchTip |
| `next-base.py` | Prints the newest stable release that is at least 3 days old |

## Change LiteLLM's behaviour

1. `soatrix/patch.sh open` puts the code in `soatrix/.work`.
2. Edit it there and commit, one commit per change. Only Python and JSON files of the main package can be changed.
3. `soatrix/patch.sh save` writes the patches.
4. Add `patches/NNNN-name.check.py`. It runs inside the image without a network. It must fail on the official release and pass on our build.
5. Open a pull request here. GitHub builds the image and runs every test, in about 10 minutes. You don't need Docker.

Keep a patch under 400 changed lines, and drop it once the official release does the same thing.

## Move to a newer release

Run `soatrix/next-base.py`. If it prints a newer release, put its two lines in `base.env`, then run `patch.sh open` and `patch.sh save` to see whether our patches still fit. Send this as its own pull request, at most once a week unless it fixes a security problem or an error we have.

## Releases

A merge to `main` publishes the tested image as `ghcr.io/soatrix/litellm:<release>-soatrix.<number>` and as `:latest`, then asks EasyPanel to deploy. The live service runs `:latest`, so **a merge goes live by itself**. The workflow only triggers the deploy, it doesn't wait for it. A merge that changes nothing but Markdown files publishes and deploys nothing.

Each deploy restarts LiteLLM and cuts off the requests running at that moment, so merge one change at a time.

To go back, revert the merge in a new pull request. If LiteLLM is down, the Founder sets the service's image to the numbered image before it, which is never overwritten, and sets it back to `:latest` once a fixed build is out.

The deploy address is the repository secret `EASYPANEL_DEPLOY_WEBHOOK`. Without it, the workflow publishes and skips the deploy.

LiteLLM's database changes only go forward. The tests start the official release again after our build on one database, so a release that breaks the way back fails.

## How the platform team works here

The chain is the same as for Paperclip: one Fix, one QA verdict on the exact head SHA, one Release. Everything goes to `Soatrix/litellm`, branch `main`.

- **Pick work.** Unresolved errors in the GlitchTip project `litellm`, highest count first, and only those LiteLLM's own code causes. A provider being down or refusing requests is not a defect here. Then a newer release, see above. At most one open pull request in this repository at a time.
- **Fix.** Clone with `gh repo clone Soatrix/litellm`, follow the steps above, and don't build or test on the Paperclip server. The check `test` on GitHub is the proof.
- **QA.** The patch check fails without the patch for the right reason, no smoke check was weakened, and nothing private is in the diff.
- **Release.** Squash merge on a green `test` check and an ACCEPT for that SHA. This puts the image live. Confirm the `publish` job passed, then on the next wake that `https://inference.soatrix.com/health/readiness` says `healthy`, and report the image name. If it isn't healthy 10 minutes after the deploy, open a revert and tell the Founder which numbered image to go back to. Resolve the GlitchTip issue once the image is live and the error stays away for 24 hours.

## The request queue

The Soatrix image spaces NVIDIA sends at 30 per minute by default. Local retries and fallbacks count. Sessions take turns. The first temporary provider 429 hands control back to the router immediately. Retries during cooldown skip that model, including pauses recorded by another worker. This applies with or without the optional provider policy. If all candidates are busy, the proxy waits and retries before committing a response. No waiting after an error is possible once streaming has started.

| Environment variable | Default | Behaviour |
|---|---|---|
| `LITELLM_QUEUE_PER_MINUTE` | 30 in this image | Set to 0 to disable queueing |
| `LITELLM_QUEUE_HOSTS` | `integrate.api.nvidia.com` | Comma-separated exact upstream host names |
| `LITELLM_QUEUE_MAX_WAIT` | 0 | Zero or unset removes the queue deadline. A positive number limits queue waits in seconds, excluding an active upstream call |
| `LITELLM_QUEUE_DB` | unset | Optional absolute SQLite path on a private writable local volume shared by workers on one host |

Remove any previous 150-second override to enable indefinite waiting. Retry-After seconds and HTTP dates take precedence over the default 15, 30 and 60 second provider pauses. The proxy handles temporary 429s on POST routes ending in /messages, /chat/completions, /completions, /embeddings and /responses. If the router returns a final 429 saying no deployments are available for the selected model, the queue honours its stated cooldown before trying the route again. This also works when the response omits the exception name. Key limits wait, known billing and permanent quota errors pass through. Other HTTP status codes pass through. Waiting ends on client disconnect. No prompts or keys are logged by the queue. Look for `queue:` in LiteLLM logs.

### Rollout and Paperclip

1. Use one worker without a database. To share the send rate and provider pauses across local workers, mount a persistent directory writable by UID 65532 and set `LITELLM_QUEUE_DB=/var/lib/soatrix-queue/queue.db` on all workers. Use the same local filesystem with SQLite locking, never independent copies or a network share. Storage errors fail closed. Monitor disk usage and lock contention.
2. Test one Paperclip canary against a saturated test provider. Check client request timeout, intermediary idle limits, adapter wall time and the claude-local outputIdleTimeoutSec watchdog (default 900 seconds, 0 disables that watchdog). Set these to accommodate the expected backlog under your operating policy. A silent HTTP connection cannot override an external timeout. Keep cancellation available. Check queue depth and memory before raising concurrency.
3. For recoverable waiting, supply a unique, stable X-Soatrix-Request-Id per logical inference POST with Authorization, X-API-Key or X-LiteLLM-API-Key. Never reuse a session or run ID for separate turns. On a connection loss, wait at least 30 seconds after the old worker stops renewing, then resubmit the same path, query, body bytes, credentials and ID. The shared scheduler restores the pending reservation's age. A live duplicate, mismatched body, completed or uncertain send returns 409. Reconcile a 409 with the original run before any new submission. Records are eligible for cleanup 24 hours after lease expiry.
4. A restart closes sockets. Only hashed identifiers, timestamps and scheduling state persist. Recovery requires client resubmission, and unmodified clients cannot resume a previous reservation automatically. The send fence covers the configured queued transport only. Do not assume exactly-once execution across other providers or external tool calls.
5. Verify the canary receives one complete response after capacity returns, with no second agent run. Restore the prior finite policy with `LITELLM_QUEUE_MAX_WAIT=150`. Drain before changing database settings or reverting the image. Keep the volume for reconciliation.

### Optional per-provider queues

Leave `LITELLM_QUEUE_PROVIDERS` unset for the default queue with first-refusal failover. To enable the policy, supply JSON or an absolute path to a read-only JSON file and restart with a positive `LITELLM_QUEUE_PER_MINUTE`. The policy replaces the host list and individual host rates replace the global rate. Keep the existing fallback order in LiteLLM. Drain, unset this variable and restart to roll back.

1. Copy [providers.example.json](providers.example.json) and review **every** deployment behind each alias. Values are illustrative operating limits. Add each exact outbound host and JSON model ID, including all fallback targets. Two aliases using the same host and ID share capacity. Only enable on a chat gateway using the patched asynchronous HTTP clients. Other transports, provider-specific paths, synchronous SDKs and external account usage are outside this policy.
2. Disable paid overages at each provider first. `free_only` records operator approval. The proxy cannot verify an account plan or guarantee a zero invoice. Use only verified free IDs. OpenRouter requires a `:free` suffix or `openrouter/free`. Do not put paid credentials or account IDs here. Leave tools, parallel calls and vision off unless verified. Use text-only routes for metered traffic where image costs cannot be bounded.
3. Set host and optional model limits in requests and tokens per minute or UTC day (`rpm`, `tpm`, `rpd`, `tpd`). Shared `units_per_day` requires integer input and output units per million tokens for each model. Reserve headroom for other clients. Reservations count failed sends too. Token estimates use serialized bytes plus message overhead and the larger of `output` and the requested maximum. Set an explicit output limit for token or unit budgets. Oversized requests skip the candidate without truncation. Use the local database above for persistence across restarts or workers. Without it, counters are per process and reset on restart.
4. Exercise a disposable canary before switching traffic. Run `python3 soatrix/smoke/run.py IMAGE BASE_IMAGE` with Docker. The test sends a streaming /v1/messages request through the proxy, forces a 429 on the first host and checks the observed model order and final event. A dashboard test alone cannot prove which provider received a request. Check each live alias separately with synthetic text and a tool call before expanding the rollout.
5. At INFO level, inspect `queue:` logs for approved host, model, remaining reservations before admission, delay and response status. Temporary refusals let the router try another candidate. If all return temporary 429s, the existing wait policy applies. Invalid requests, permanent errors and uncertain sends require investigation. The proxy cannot keep a disconnected client alive.

## Errors

Errors go to GlitchTip through the service's `SENTRY_DSN`, the same setting as the official image. Each one names our build, for example `soatrix-litellm@v1.114.2-soatrix.3`.

## Licence

LiteLLM is MIT, apart from the enterprise parts, which may not be redistributed without a BerriAI licence. Our image leaves them out, and patches may not touch them.

### Inference failure diagnostics

For queued requests, match the generated X-Soatrix-Trace-Id on HTTP errors to queue logs. The provider stage records errors on managed outbound sends. The gateway stage records the status sent back before any client-side error translation. Status 0 means no HTTP status was observed for that event. Attempts count managed sends, elapsed_ms starts at queue entry. Cancellation or a disconnect can occur after a send. Do not infer that replay is safe. An HTTP 200 stream can still contain an application error. These records omit request and response bodies, headers, URLs and exception messages.

### Bound concurrent sends per provider

Optional host setting `max_inflight` accepts an integer from 1 to 1024. Omit it to preserve the existing behaviour. Choose a value from the actual upstream allowance. This is separate from RPM and covers all listed models on one exact host. It cannot combine separate hostnames for one shared account. Saturation returns a temporary refusal to the existing fallback path before reserving tokens. The slot stays occupied until response close, stream exhaustion or cancellation. A successful stream must always be consumed or closed by its caller.

Use one worker in memory. For multiple workers use the same private local queue database path on Linux and identical settings for all workers. The queue uses advisory locks on sibling .slot files. Do not delete those files while workers are active. Closing handles or exiting a worker frees its locks. Drain before changing policy. To roll back, remove max_inflight and restart after draining. Validate fallback with a separately approved provider, matching tool support and context, and an independent quota before directing production traffic.
