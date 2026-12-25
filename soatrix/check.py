#!/usr/bin/env python3
"""Check that a change follows soatrix/README.md. Usage: check.py [BASE_REF]"""

import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
OUR_FILES = ("soatrix/", ".github/workflows/", "AGENTS.md")
PATCHABLE = re.compile(r"litellm/.+\.(py|json)")
SEPARATE_PACKAGES = (
    "litellm/enterprise/",
    "litellm/proxy/enterprise/",
    "litellm/proxy-extras/",
    "litellm/packaging/",
    "litellm/ui/",
    "litellm/rust/",
    "litellm/deploy/",
    "litellm/scripts/",
)
MAX_CHANGED_LINES = 400


def patch_problems(patch: pathlib.Path) -> list[str]:
    text = patch.read_text()
    paths = {p for line in re.findall(r"^diff --git a/(.+) b/(.+)$", text, re.M) for p in line}
    changed = len(re.findall(r"^[+-](?![+-]{2} )", text, re.M))
    problems = [
        f"{patch.name}: {path} can't be patched, only Python and JSON files of the main package can"
        for path in sorted(paths)
        if not PATCHABLE.fullmatch(path) or path.startswith(SEPARATE_PACKAGES)
    ]
    if not paths:
        problems.append(f"{patch.name}: changes no file")
    if changed > MAX_CHANGED_LINES:
        problems.append(f"{patch.name}: {changed} changed lines, the limit is {MAX_CHANGED_LINES}")
    if not patch.with_suffix(".check.py").exists():
        problems.append(f"{patch.name}: add {patch.with_suffix('.check.py').name}, a script that fails without the patch")
    return problems


def main() -> int:
    patches = sorted((HERE / "patches").glob("*.patch"))
    problems = [problem for patch in patches for problem in patch_problems(patch)]
    names = {patch.with_suffix(".check.py").name for patch in patches}
    problems += [f"{c.name}: has no patch" for c in (HERE / "patches").glob("*.check.py") if c.name not in names]
    if len(sys.argv) > 1:
        diff = subprocess.run(
            ["git", "diff", "--name-only", f"{sys.argv[1]}...HEAD"], capture_output=True, text=True, check=True, cwd=HERE.parent
        )
        problems += [
            f"{path}: changing LiteLLM's code here has no effect, use soatrix/patch.sh"
            for path in diff.stdout.splitlines()
            if not path.startswith(OUR_FILES)
        ]
    print("\n".join(problems) or f"{len(patches)} patches, all fine")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
