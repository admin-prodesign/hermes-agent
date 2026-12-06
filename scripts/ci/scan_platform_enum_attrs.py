#!/usr/bin/env python3
"""Scan production trees for ``Platform.<ATTR>`` references missing from ``gateway.config.Platform``."""

from __future__ import annotations

import argparse
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = ("gateway", "agent", "cron", "hermes_cli", "plugins", "tools", "scripts")
_UPPER_MEMBER_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def extract_platform_members(root: Path = ROOT) -> set[str]:
    """Parse declared ``Platform`` enum member names from ``gateway/config.py`` without importing it."""
    config_path = root / "gateway" / "config.py"
    tree = ast.parse(config_path.read_text(encoding="utf-8-sig"), filename=str(config_path))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Platform":
            members: set[str] = set()
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if isinstance(target, ast.Name) and _UPPER_MEMBER_RE.match(target.id):
                            members.add(target.id)
                elif isinstance(stmt, ast.AnnAssign):
                    if isinstance(stmt.target, ast.Name) and _UPPER_MEMBER_RE.match(stmt.target.id):
                        members.add(stmt.target.id)
            return members
    raise RuntimeError(f"Could not locate `class Platform` in {config_path}")


def _platform_attr_uses(path: Path) -> list[tuple[int, str]]:
    """Return ``(lineno, attr)`` pairs for ``Platform.<UPPER>`` AST attribute expressions."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"), filename=str(path))
    except SyntaxError:
        return []
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "Platform"
            and _UPPER_MEMBER_RE.match(node.attr)
        ):
            found.append((node.lineno, node.attr))
    return found


def scan_platform_enum_attrs(
    root: Path = ROOT,
    dirs: tuple[str, ...] = SCAN_DIRS,
) -> list[str]:
    """Return violations for every ``Platform.<ATTR>`` AST use missing from ``gateway.config.Platform``."""
    members = extract_platform_members(root)
    errors: list[str] = []
    for rel in dirs:
        base = root / rel
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if path.name.startswith("."):
                continue
            rel_path = path.relative_to(root).as_posix()
            for lineno, attr in _platform_attr_uses(path):
                if attr not in members:
                    errors.append(
                        f"{rel_path}:{lineno}: Platform.{attr} is not a core Platform enum member — "
                        f"use registered_trait(...), Platform({attr.lower()!r}), or plugin platform dispatch instead"
                    )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    members = extract_platform_members(root)
    errors = scan_platform_enum_attrs(root)
    print(f"Builtin Platform members ({len(members)}): {', '.join(sorted(members))}")
    if errors:
        print(f"\nMISSING enum members ({len(errors)} violation(s)):")
        for line in errors:
            print(f"  {line}")
        return 1
    print("\nOK: every Platform.<ATTR> reference resolves to a declared enum member.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
