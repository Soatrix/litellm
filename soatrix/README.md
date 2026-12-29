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

The Soatrix image spaces NVIDIA sends at 30 per minute by default. Local retries and fallbacks count. Sessions take turns. After two refusals a cooling model gives the router a chance to use a fallback. If all candidates are busy, the proxy waits and retries before committing a response. No waiting after an error is possible once streaming has started.

| Environment variable | Default | Behaviour |
|---|---|---|
| `LITELLM_QUEUE_PER_MINUTE` | 30 in this image | Set to 0 to disable queueing |
| `LITELLM_QUEUE_HOSTS` | `integrate.api.nvidia.com` | Comma-separated exact upstream host names |
| `LITELLM_QUEUE_MAX_WAIT` | 0 | Zero or unset removes the queue deadline. A positive number limits queue waits in seconds, excluding an active upstream call |
| `LITELLM_QUEUE_DB` | unset | Optional absolute SQLite path on a private writable local volume shared by workers on one host |

Remove any previous 150-second override to enable indefinite waiting. Retry-After seconds and HTTP dates take precedence over the default 15, 30 and 60 second provider pauses. The proxy handles temporary 429s on POST routes ending in /messages, /chat/completions, /completions, /embeddings and /responses. Key limits wait, known billing and permanent quota errors pass through. Other HTTP status codes pass through. Waiting ends on client disconnect. No prompts or keys are logged by the queue. Look for `queue:` in LiteLLM logs.

### Rollout and Paperclip

1. Use one worker without a database. To share the send rate and provider pauses across local workers, mount a persistent directory writable by UID 65532 and set `LITELLM_QUEUE_DB=/var/lib/soatrix-queue/queue.db` on all workers. Use the same local filesystem with SQLite locking, never independent copies or a network share. Storage errors fail closed. Monitor disk usage and lock contention.
2. Test one Paperclip canary against a saturated test provider. Check client request timeout, intermediary idle limits, adapter wall time and the claude-local outputIdleTimeoutSec watchdog (default 900 seconds, 0 disables that watchdog). Set these to accommodate the expected backlog under your operating policy. A silent HTTP connection cannot override an external timeout. Keep cancellation available. Check queue depth and memory before raising concurrency.
3. For recoverable waiting, supply a unique, stable X-Soatrix-Request-Id per logical inference POST with Authorization, X-API-Key or X-LiteLLM-API-Key. Never reuse a session or run ID for separate turns. On a connection loss, wait at least 30 seconds after the old worker stops renewing, then resubmit the same path, query, body bytes, credentials and ID. The shared scheduler restores the pending reservation's age. A live duplicate, mismatched body, completed or uncertain send returns 409. Reconcile a 409 with the original run before any new submission. Records are eligible for cleanup 24 hours after lease expiry.
4. A restart closes sockets. Only hashed identifiers, timestamps and scheduling state persist. Recovery requires client resubmission, and unmodified clients cannot resume a previous reservation automatically. The send fence covers the configured queued transport only. Do not assume exactly-once execution across other providers or external tool calls.
5. Verify the canary receives one complete response after capacity returns, with no second agent run. Restore the prior finite policy with `LITELLM_QUEUE_MAX_WAIT=150`. Drain before changing database settings or reverting the image. Keep the volume for reconciliation.

## Errors

Errors go to GlitchTip through the service's `SENTRY_DSN`, the same setting as the official image. Each one names our build, for example `soatrix-litellm@v1.114.2-soatrix.3`.

## Licence

LiteLLM is MIT, apart from the enterprise parts, which may not be redistributed without a BerriAI licence. Our image leaves them out, and patches may not touch them.
