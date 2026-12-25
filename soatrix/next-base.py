#!/usr/bin/env python3
"""Print the newest stable LiteLLM release that is at least 3 days old, ready for base.env.

Prints "up to date" when base.env already has it. Release candidates and dev builds are ignored.
"""

import datetime
import json
import pathlib
import re
import sys
import urllib.request

URL = "https://hub.docker.com/v2/repositories/litellm/litellm/tags?page_size=100&name=v1."
MIN_AGE = datetime.timedelta(days=3)


def version(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name[1:].split("."))


def main() -> int:
    current = re.search(r"^BASE_VERSION=(\S+)", (pathlib.Path(__file__).parent / "base.env").read_text(), re.M)[1]
    with urllib.request.urlopen(URL, timeout=30) as response:
        tags = json.load(response)["results"]
    now = datetime.datetime.now(datetime.timezone.utc)
    ready = [
        tag
        for tag in tags
        if re.fullmatch(r"v\d+\.\d+\.\d+", tag["name"])
        and now - datetime.datetime.fromisoformat(tag["last_updated"].replace("Z", "+00:00")) >= MIN_AGE
    ]
    newest = max(ready, key=lambda tag: version(tag["name"]), default=None)
    if newest is None or version(newest["name"]) <= version(current):
        print(f"up to date ({current})")
        return 0
    print(f"BASE_VERSION={newest['name']}\nBASE_DIGEST={newest['digest']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
