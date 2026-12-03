#!/usr/bin/env python3
"""List Platform enum attribute uses under key trees and flag names missing from the enum."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = ("gateway", "agent", "cron", "hermes_cli", "plugins", "tools", "scripts")
_ATTR_RE = re.compile(r"\bPlatform\.([A-Z][A-Z0-9_]*)\b")


def main() -> int:
    sys.path.insert(0, str(ROOT))
    from gateway.config import Platform  # noqa: WPS433 — script entry

    members = set(Platform.__members__.keys())
    hits: dict[str, list[str]] = {}
    for rel in SCAN_DIRS:
        base = ROOT / rel
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if path.name.startswith("."):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for match in _ATTR_RE.finditer(text):
                name = match.group(1)
                hits.setdefault(name, []).append(str(path.relative_to(ROOT)))

    missing = {name: paths for name, paths in sorted(hits.items()) if name not in members}
    print(f"Builtin Platform members ({len(members)}): {', '.join(sorted(members))}")
    print(f"Distinct Platform.<ATTR> uses: {len(hits)}")
    if missing:
        print("\nMISSING enum members (AttributeError at runtime if evaluated):")
        for name, paths in missing.items():
            uniq = sorted(set(paths))
            print(f"  Platform.{name} — {len(uniq)} file(s)")
            for p in uniq[:8]:
                print(f"    {p}")
            if len(uniq) > 8:
                print(f"    ... and {len(uniq) - 8} more")
        return 1
    print("\nOK: every Platform.<ATTR> reference resolves to a declared enum member.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())