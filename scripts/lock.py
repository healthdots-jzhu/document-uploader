"""Lock dependencies and export one requirements file per container image.

    uv run scripts/lock.py           # after editing [dependency-groups] in pyproject.toml
    uv run scripts/lock.py --check   # CI: fail if uv.lock or src/requirements/*.txt are stale

The images build from src/ alone and install with pip from the exported, hash-pinned files,
so they need neither uv nor pyproject.toml in their build context.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "src" / "requirements"
IMAGE_GROUPS = ("lambda", "upload", "scanner")


def export(group: str) -> str:
    return subprocess.run(
        ["uv", "export", "--frozen", "--only-group", group, "--no-emit-project",
         "--format", "requirements-txt", "--quiet"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout


def main() -> int:
    check = "--check" in sys.argv[1:]
    subprocess.run(["uv", "lock", *(["--check"] if check else [])], cwd=ROOT, check=True)
    stale = []
    for group in IMAGE_GROUPS:
        target = REQUIREMENTS / f"{group}.txt"
        content = export(group)
        if check:
            if not target.exists() or target.read_text(encoding="utf-8") != content:
                stale.append(target.relative_to(ROOT).as_posix())
        else:
            target.write_text(content, encoding="utf-8", newline="\n")
            print(f"wrote {target.relative_to(ROOT).as_posix()}")
    if stale:
        print(f"Out of date: {', '.join(stale)}. Run: uv run scripts/lock.py", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
