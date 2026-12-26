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

Requests over a per-minute limit wait instead of failing. Set these on the LiteLLM service:

| Variable | Meaning | In our image |
|---|---|---|
| `LITELLM_QUEUE_PER_MINUTE` | Requests a minute to NVIDIA, evenly spaced. `0` turns the queue off | `30` |
| `LITELLM_QUEUE_HOSTS` | Provider hosts it covers, separated by commas | `integrate.api.nvidia.com` |
| `LITELLM_QUEUE_MAX_WAIT` | Longest wait in seconds | `150` |

- Agents take turns, told apart by the session id that Claude Code sends.
- Every send counts, also LiteLLM's own retries and fallbacks.
- A model that NVIDIA refuses is paused for 15, 30, then 60 seconds. After the second refusal in a row, LiteLLM's fallbacks get their chance.
- After the longest wait the client gets a 429 and sends the request again. Claude Code does this by itself.
- The queue is per process, so run one LiteLLM worker. A restart drops waiting requests.
- Look for lines starting with `queue:` in the LiteLLM log.

## Errors

Errors go to GlitchTip through the service's `SENTRY_DSN`, the same setting as the official image. Each one names our build, for example `soatrix-litellm@v1.114.2-soatrix.3`.

## Licence

LiteLLM is MIT, apart from the enterprise parts, which may not be redistributed without a BerriAI licence. Our image leaves them out, and patches may not touch them.
