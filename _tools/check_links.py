#!/usr/bin/env python3
"""Verify that every relative markdown link across ICM contracts resolves on disk."""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
IGNORE_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "models", ".cxx", ".gradle", "build"}


def main() -> int:
    md_files = [
        p
        for p in ROOT.rglob("*.md")
        if not any(part in IGNORE_DIRS for part in p.relative_to(ROOT).parts)
    ]
    broken: list[str] = []

    for md in sorted(md_files):
        text = md.read_text(encoding="utf-8", errors="replace")
        for match in LINK_RE.finditer(text):
            raw_target = match.group(1).strip().split("#", 1)[0]
            if not raw_target or raw_target.startswith(("http://", "https://", "mailto:", "file://")):
                continue
            resolved = (md.parent / raw_target).resolve()
            if not resolved.exists():
                broken.append(f"{md.relative_to(ROOT)} -> {raw_target}")

    if broken:
        print("Broken links found:", file=sys.stderr)
        for item in broken:
            print(f"  {item}", file=sys.stderr)
        return 1

    print(f"OK: verified links across {len(md_files)} markdown files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
