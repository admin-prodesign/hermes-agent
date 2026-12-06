#!/usr/bin/env python3
"""Unified stdlib-only check for house overlay drift after upstream tag merges.

Guards the three recurring post-overlay failure classes:
1. Retired ``Platform.<ATTR>`` enum references (PR #121).
2. Unresolved first-party imports after upstream compat remapping (PR #122).
3. Path-launched ``tools/*.py`` MCP entry scripts shadowed by ``tools/mcp/`` (PR #123).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ci.scan_platform_enum_attrs import scan_platform_enum_attrs
from scripts.ci.scan_unresolved_imports import ScanContext, mcp_sdk_shadow_guards, scan_tree


def check_house_overlay(root: Path = ROOT) -> dict[str, list[str]]:
    """Run all three overlay-drift checks against *root* and return violations by category."""
    ctx = ScanContext.build(root, include_tests=False)
    unresolved, _ = scan_tree(ctx)
    return {
        "platform_enum_attrs": scan_platform_enum_attrs(root),
        "unresolved_first_party_imports": unresolved,
        "mcp_sdk_shadow_guards": mcp_sdk_shadow_guards(root),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    results = check_house_overlay(root)
    total = sum(len(items) for items in results.values())
    for name, items in results.items():
        status = "OK" if not items else f"FAIL ({len(items)})"
        print(f"[{status}] {name}")
        for item in items:
            print(f"  {item}")
    if total:
        print(f"\nFAIL: {total} house overlay drift violation(s) found.")
        return 1
    print("\nOK: all house overlay drift checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
