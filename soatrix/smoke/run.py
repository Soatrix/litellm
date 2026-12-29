#!/usr/bin/env python3
"""Check a built image the way our agents use it. Usage: run.py IMAGE BASE_IMAGE [--claude PATH]

Needs only Docker, Python and, for the agent check, the Claude Code program. It starts the current
release first, then our build, then the release again, all on one database, so it also proves that we
can upgrade and switch back.
"""

import argparse
import json
import os
import pathlib
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable

HERE = pathlib.Path(__file__).resolve().parent
RUN = f"smoke-{secrets.token_hex(3)}"
MASTER = f"sk-{secrets.token_hex(16)}"
PRIVATE_TEXT = "private-prompt-text-7731"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
RESULTS: list[tuple[str, str | None]] = []


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True)
    if check and done.returncode:
        raise RuntimeError(f"docker {args[0]}: {done.stderr.strip()[-800:]}")
    return done.stdout.strip()


def call(url: str, body: dict | None = None, key: str = "", timeout: int = 200) -> tuple[int, str]:
    headers = {"Content-Type": "application/json", "anthropic-version": "2023-06-01"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, headers)
    try:
        with OPENER.open(request, timeout=timeout) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def check(name: str, test: Callable[[], object]) -> None:
    try:
        test()
        problem = None
    except Exception as error:  # noqa: BLE001  # every failure becomes a line in the report
        problem = f"{type(error).__name__}: {error}"[:700]
    RESULTS.append((name, problem))
    print(f"{'PASS' if problem is None else 'FAIL'}  {name}" + (f"\n      {problem}" if problem else ""), flush=True)


def expect(condition: object, message: object) -> None:
    if not condition:
        raise AssertionError(message)


def port_of(name: str, port: int) -> str:
    return "http://127.0.0.1:" + docker("port", name, f"{port}/tcp").splitlines()[0].rsplit(":", 1)[1]


def proxy_log() -> str:
    done = subprocess.run(["docker", "logs", "--tail", "40", f"{RUN}-proxy"], capture_output=True, text=True)
    return done.stdout + done.stderr


def wait_for_database() -> None:
    deadline = time.time() + 60
    while time.time() < deadline:
        if docker("exec", f"{RUN}-db", "pg_isready", "-h", "127.0.0.1", check=False).endswith("accepting connections"):
            return
        time.sleep(0.5)
    raise RuntimeError("the test database did not start")


def start_proxy(image: str, policy: dict | None = None) -> str:
    docker("rm", "-f", f"{RUN}-proxy", check=False)
    docker(
        "run", "-d", "--name", f"{RUN}-proxy", "--network", RUN, "-p", "127.0.0.1::4000",
        "-v", f"{HERE / 'litellm-settings.yaml'}:/config.yaml:ro",
        "-e", f"LITELLM_MASTER_KEY={MASTER}", "-e", "LITELLM_SALT_KEY=smoke-salt",
        "-e", "DATABASE_URL=postgresql://postgres@db:5432/postgres",
        "-e", "SENTRY_DSN=http://smoke@fake:9000/5", "-e", "LITELLM_QUEUE_HOSTS=fake,busy",
        *(["-e", f"LITELLM_QUEUE_PROVIDERS={json.dumps(policy)}"] if policy else []),
        image, "--config", "/config.yaml", "--port", "4000",
    )  # fmt: skip
    url = port_of(f"{RUN}-proxy", 4000)
    deadline = time.time() + 240
    while time.time() < deadline:
        try:
            status, text = call(f"{url}/health/readiness")
            if status == 200 and '"connected"' in text:
                return url
        except OSError:
            pass
        if docker("inspect", "-f", "{{.State.Running}}", f"{RUN}-proxy") != "true":
            break
        time.sleep(1)
    raise RuntimeError("LiteLLM did not become ready:\n" + proxy_log())


def messages(url: str, key: str, model: str, *, timeout: int = 200, **extra: object) -> tuple[int, str]:
    body = {"model": model, "max_tokens": 200, "messages": [{"role": "user", "content": PRIVATE_TEXT}], **extra}
    return call(f"{url}/v1/messages", body, key, timeout=timeout)


def answers(url: str, key: str) -> None:
    status, text = messages(url, key, "soatrix-coding", stream=True)
    expect(status == 200 and "Hello from the smoke test." in text and "message_stop" in text, (status, text[:400]))


def make_key(url: str, **limits: object) -> str:
    status, text = call(f"{url}/key/generate", {"models": [], **limits}, MASTER)
    expect(status == 200, (status, text[:400]))
    return json.loads(text)["key"]


def same_settings(image: str, base: str) -> None:
    def settings(name: str) -> dict:
        config = json.loads(docker("inspect", "-f", "{{json .Config}}", name))
        env = dict(item.split("=", 1) for item in config["Env"])
        for ours_only in ("SENTRY_RELEASE", "LITELLM_QUEUE_PER_MINUTE"):
            env.pop(ours_only, None)
        kept = {k: config.get(k) or None for k in ("User", "Entrypoint", "Cmd", "WorkingDir", "ExposedPorts")}
        return {**kept, "Env": env, "Healthcheck": config.get("Healthcheck"), "StopSignal": config.get("StopSignal")}

    ours, theirs = settings(image), settings(base)
    expect(ours == theirs, {k: (ours[k], theirs[k]) for k in ours if ours[k] != theirs[k]})


def no_enterprise(image: str) -> None:
    script = "find / -xdev \\( -name 'litellm_enterprise*' -o -path '*/litellm/enterprise' \\) 2>/dev/null; true"
    found = docker("run", "--rm", "-u", "0", "--entrypoint", "sh", image, "-c", script)
    expect(not found, found)


def patch_check(image: str, script: pathlib.Path) -> int:
    command = [
        "docker", "run", "--rm", "-i", "--network", "none", "-e", "LITELLM_QUEUE_PER_MINUTE=0",
        "-e", "LITELLM_LOCAL_MODEL_COST_MAP=True", "--entrypoint", "python", image, "-",
    ]  # fmt: skip
    done = subprocess.run(command, input=script.read_bytes(), capture_output=True)
    if done.returncode:
        print(done.stderr.decode(errors="replace")[-600:])
    return done.returncode


def patches_work(image: str, base: str) -> None:
    for patch in sorted((HERE.parent / "patches").glob("*.patch")):
        script = patch.with_suffix(".check.py")
        expect(script.exists(), f"{patch.name} has no {script.name}")
        expect(patch_check(base, script) != 0, f"{script.name} already passes without the patch")
        expect(patch_check(image, script) == 0, f"{script.name} fails on our build")


def agent_run(url: str, key: str, claude: str) -> None:
    with tempfile.TemporaryDirectory() as folder:
        target = pathlib.Path(folder) / "note.txt"
        target.write_text("The word is PINEAPPLE-42\n")
        env = {
            "PATH": os.environ["PATH"], "HOME": folder, "ANTHROPIC_BASE_URL": url, "ANTHROPIC_AUTH_TOKEN": key,
            "ANTHROPIC_MODEL": "soatrix-coding", "ANTHROPIC_DEFAULT_HAIKU_MODEL": "soatrix-coding",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }  # fmt: skip
        prompt = f"Read the file and tell me the word. SMOKE_FILE={target}=END"
        done = subprocess.run(
            [claude, "-p", prompt, "--allowedTools", "Read", "--output-format", "json"],
            cwd=folder, env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
        )  # fmt: skip
        expect(done.returncode == 0 and "PINEAPPLE-42" in done.stdout, (done.stdout[-500:], done.stderr[-300:]))


def falls_back(url: str, key: str) -> None:
    status, text = messages(url, key, "soatrix-reasoning")
    expect(status == 200 and "Hello from the smoke test." in text, (status, text[:400]))


def key_limit_waits(url: str) -> None:
    key = make_key(url, rpm_limit=2)
    codes = [messages(url, key, "soatrix-coding")[0] for _ in range(3)]
    expect(codes == [200, 200, 200], codes)


def refusal_waits(url: str, key: str, fake: str) -> None:
    status, text = messages(url, key, "soatrix-flaky", stream=True)
    sends = [m for m in json.loads(call(f"{fake}/seen")[1])["models"] if "flaky" in m]
    expect(status == 200 and "message_stop" in text and len(sends) == 2, (status, text[:400], len(sends)))


def saturation_recovers(url: str, key: str, fake: str) -> None:
    status, text = messages(url, key, "soatrix-saturated", stream=True)
    sends = [m for m in json.loads(call(f"{fake}/seen")[1])["models"] if "saturated-" in m]
    expect(status == 200 and "message_stop" in text and len(sends) == 5 and len(set(sends)) == 2,
           (status, text[:400], sends))


def provider_switch(url: str, key: str, fake: str, image: str | None = None) -> None:
    models = {"busy": "smoke/overloaded", "alternate": "smoke-recovery"}
    policy = {host: {"rpm": 120, "free_only": True, "models": {name: {"context": 8192, "output": 200}}}
              for host, name in models.items()}
    if image:
        url = start_proxy(image, policy)
    before = len(json.loads(call(f"{fake}/seen")[1])["models"])
    try:
        status, text = messages(url, key, "queue-origin", timeout=40, stream=True)
    except TimeoutError:
        status, text = 0, "timeout before cooldown expired"
    sends = json.loads(call(f"{fake}/seen")[1])["models"][before:]
    if status != 200 or "message_stop" not in text or sends != list(models.values()):
        log = proxy_log()
        diagnostic = [line.split("queue: ", 1)[1][:100] for line in log.splitlines() if "queue: " in line]
        raise AssertionError((status, sends[:10], diagnostic[-4:], text[:180]))
    print("Observed provider sends", sends, flush=True)
    time.sleep(1)
    status, text = messages(url, key, "queue-origin", timeout=40, stream=True)
    sends = json.loads(call(f"{fake}/seen")[1])["models"][before:]
    expect(status == 200 and "message_stop" in text and sends == [*models.values(), models["alternate"]],
           (status, sends[:10], text[:180]))
    print("Observed sends after second request during cooldown", sends, flush=True)


def reports_errors(url: str, key: str, fake: str, release: str) -> None:
    status, _ = messages(url, key, "soatrix-dead")
    expect(status >= 500, status)
    deadline = time.time() + 30
    while time.time() < deadline:
        events = json.loads(call(f"{fake}/seen")[1])["events"]
        errors = [e for e in events if "pretend outage" in e]
        if errors:
            expect(release in errors[-1], f"the event does not name the build {release}")
            expect(not any(PRIVATE_TEXT in e for e in events), "a prompt was sent to GlitchTip")
            expect(not any(MASTER in e or key in e for e in events), "a key was sent to GlitchTip")
            return
        time.sleep(1)
    raise AssertionError("no error reached GlitchTip")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("base")
    parser.add_argument("--claude")
    args = parser.parse_args()
    env = json.loads(docker("inspect", "-f", "{{json .Config.Env}}", args.image))
    release = next((e.split("=", 1)[1] for e in env if e.startswith("SENTRY_RELEASE=")), "missing")

    check("settings match the official image", lambda: same_settings(args.image, args.base))
    check("no enterprise-licensed files", lambda: no_enterprise(args.image))
    check("every patch has a check that proves it", lambda: patches_work(args.image, args.base))
    docker("network", "create", RUN)
    try:
        docker(
            "run", "-d", "--name", f"{RUN}-db", "--network", RUN, "--network-alias", "db",
            "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:16-alpine",
        )  # fmt: skip
        docker(
            "run", "-d", "--name", f"{RUN}-fake", "--network", RUN, "--network-alias", "fake",
            "--network-alias", "busy", "--network-alias", "alternate", "-p", "127.0.0.1::9000",
            "-v", f"{HERE / 'fake_services.py'}:/fake.py:ro", "--entrypoint", "python", args.base, "/fake.py",
        )  # fmt: skip
        wait_for_database()
        fake = port_of(f"{RUN}-fake", 9000)
        old = start_proxy(args.base)
        key = make_key(old)
        check("the official image answers (starting point)", lambda: answers(old, key))
        new = start_proxy(args.image)
        check("our build answers with a key made before the upgrade", lambda: answers(new, key))
        check("a failing model falls back", lambda: falls_back(new, key))
        check("requests over a key's per-minute limit wait", lambda: key_limit_waits(new))
        check("a request NVIDIA refuses is sent again after a pause", lambda: refusal_waits(new, key, fake))
        check("primary and fallback both saturate then recover", lambda: saturation_recovers(new, key, fake))
        check("errors reach GlitchTip, named by build, without prompts or keys", lambda: reports_errors(new, key, fake, release))
        if args.claude:
            check("Claude Code reads a file and answers through it", lambda: agent_run(new, key, args.claude))
        check("default queue yields on first 429", lambda: provider_switch(new, key, fake))
        check("provider policy switches hosts once and streams to completion", lambda: provider_switch(new, key, fake, args.image))
        back = start_proxy(args.base)
        check("switching back to the official image works", lambda: answers(back, key))
    except RuntimeError as error:
        RESULTS.append(("start-up", str(error)))
        print(f"FAIL  {error}")
    finally:
        docker("rm", "-f", "-v", f"{RUN}-proxy", f"{RUN}-fake", f"{RUN}-db", check=False)
        docker("network", "rm", RUN, check=False)
    failed = [name for name, problem in RESULTS if problem]
    print(f"\n{len(RESULTS) - len(failed)} of {len(RESULTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
