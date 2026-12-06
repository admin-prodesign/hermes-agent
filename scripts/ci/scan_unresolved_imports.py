#!/usr/bin/env python3
"""Walk Python sources and report absolute imports that do not resolve.

Resolution order for each imported module (after applying ``hermes_agent.compat.moves``):

1. A file or package under the repository root (first-party).
2. CPython stdlib (``sys.stdlib_module_names``).
3. A project dependency listed in ``pyproject.toml`` / ``uv.lock`` (reported as
   third-party; does not fail the scan).

Relative imports are resolved from the importing file's package. Namespace-only
guesses and dynamic ``__import__`` with non-literal names are skipped.

Overlay audit (``--overlay-audit``): house-only ``.py`` files under directories
upstream moved, shimmed, or deleted between official v0.23.5 (``a428f5344f``) and
v0.23.6 (``a6d60eda2a``), first-party imports in production code whose target
module no longer exists after compat remapping, and top-level ``tools/*.py``
scripts that import the PyPI ``mcp`` SDK without ``sys.path`` hardening (the
in-tree ``tools/mcp/`` package shadows the SDK when Python launches a script by
path).

Usage:
    python scripts/ci/scan_unresolved_imports.py [--include-tests] [--overlay-audit] [repo_root]

Exit 1 when any unresolved first-party import remains in the scanned tree.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path, PurePosixPath
from dataclasses import dataclass, field
from typing import Iterable

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hermes_agent.compat.finder import current_name
from hermes_agent.compat.moves import MOVES

UPSTREAM_PEEL_235 = "a428f5344f777ccafe389c79d5b09384abef1437"
UPSTREAM_PEEL_236 = "a6d60eda2aa6d0bf59189a79647ca8e35600a141"

_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "apps", "website", "ui-tui"}


def _git_ls_files(root: Path, pattern: str = "*.py") -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", pattern],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"git ls-files failed: {proc.stderr.decode(errors='replace')}")
    return [p.replace("\\", "/") for p in proc.stdout.decode(errors="replace").split("\0") if p.endswith(".py")]


def _top_level_packages(root: Path, files: Iterable[str]) -> set[str]:
    names: set[str] = set()
    for rel in files:
        parts = PurePosixPath(rel).parts
        if not parts:
            continue
        names.add(parts[0])
        if len(parts) > 1 and (root / parts[0] / "__init__.py").is_file():
            names.add(parts[0])
    for path in root.iterdir():
        if path.is_dir() and (path / "__init__.py").is_file():
            names.add(path.name)
        elif path.suffix == ".py" and path.name != "conftest.py":
            names.add(path.stem)
    return names


def _third_party_roots(root: Path) -> set[str]:
    roots: set[str] = set()
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8-sig"))
        project = data.get("project", {})
        for section in ("dependencies", "optional-dependencies"):
            block = project.get(section.replace("-", "_"), project.get(section, {}))
            if isinstance(block, list):
                for req in block:
                    name = req.split("[", 1)[0].split(";", 1)[0].split(">=", 1)[0].split("==", 1)[0].strip()
                    if name:
                        roots.add(name.lower().replace("-", "_").split("_")[0])
            elif isinstance(block, dict):
                for reqs in block.values():
                    for req in reqs:
                        name = req.split("[", 1)[0].split(";", 1)[0].split(">=", 1)[0].split("==", 1)[0].strip()
                        if name:
                            roots.add(name.lower().replace("-", "_").split("_")[0])
    lock = root / "uv.lock"
    if lock.is_file():
        for line in lock.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("name = "):
                pkg = line.split("=", 1)[1].strip().strip('"')
                roots.add(pkg.lower().replace("-", "_").split("_")[0])
    # Common PyPI name → import-root aliases the lock does not spell out.
    roots.update(
        {
            "pillow",
            "yaml",
            "dotenv",
            "dateutil",
            "google",
            "botocore",
            "boto3",
            "cv2",
            "sklearn",
            "multipart",
            "jwt",
            "bs4",
            "lxml",
            "socks",
            "OpenSSL",
            "cryptography",
            "browser_cookie3",
            "browser_cookie",
            "aiohttp",
            "httpx",
            "pydantic",
            "numpy",
            "pandas",
        }
    )
    return {r.lower() for r in roots}


def _load_moves_for_root(root: Path) -> dict[str, str]:
    """Read ``MOVES`` from *root* when scanning another checkout; fall back to local ``MOVES``."""
    moves_path = root / "hermes_agent" / "compat" / "moves.py"
    if not moves_path.is_file():
        return MOVES
    try:
        tree = ast.parse(moves_path.read_text(encoding="utf-8-sig"), filename=str(moves_path))
        for stmt in tree.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == "MOVES" and stmt.value is not None:
                parsed = ast.literal_eval(stmt.value)
                if isinstance(parsed, dict):
                    return parsed
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name) and target.id == "MOVES":
                        parsed = ast.literal_eval(stmt.value)
                        if isinstance(parsed, dict):
                            return parsed
    except (OSError, SyntaxError, ValueError):
        return MOVES
    return MOVES


@dataclass
class ScanContext:
    root: Path
    files: list[str] = field(default_factory=list)
    first_party: set[str] = field(default_factory=set)
    third_party: set[str] = field(default_factory=set)
    moves: dict[str, str] = field(default_factory=lambda: dict(MOVES))

    @classmethod
    def build(cls, root: Path, *, include_tests: bool) -> ScanContext:
        files = _git_ls_files(root)
        if not include_tests:
            files = [f for f in files if not f.startswith("tests/")]
        return cls(
            root=root,
            files=files,
            first_party=_top_level_packages(root, files),
            third_party=_third_party_roots(root),
            moves=_load_moves_for_root(root),
        )


def _module_path(ctx: ScanContext, module: str) -> Path | None:
    parts = module.split(".")
    if not parts or parts[0] not in ctx.first_party:
        return None
    root = ctx.root
    base = root.joinpath(*parts)
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py")
    init = base / "__init__.py"
    if init.is_file():
        return init
    # PEP 420 namespace: directory without __init__.py
    if base.is_dir():
        return base
    parent = root.joinpath(*parts[:-1]) if len(parts) > 1 else None
    if parent is not None and parent.with_suffix(".py").is_file():
        return parent.with_suffix(".py")
    return None


def _remapped(module: str, moves: dict[str, str] | None = None) -> str:
    return current_name(module, MOVES if moves is None else moves) or module


def _resolve_absolute(ctx: ScanContext, module: str) -> tuple[str, str]:
    """Return (kind, detail) where kind is ok|third_party|unresolved."""
    if not module:
        return "unresolved", "empty module"
    target = _remapped(module, ctx.moves)
    top = target.split(".", 1)[0]
    if _module_path(ctx, target) is not None:
        return "ok", target
    stdlib = getattr(sys, "stdlib_module_names", None) or set()
    if top in stdlib:
        return "ok", f"stdlib:{target}"
    if top.lower() in ctx.third_party or top not in ctx.first_party:
        return "third_party", target
    return "unresolved", target


def _relative_module(relpath: str, node: ast.ImportFrom) -> str | None:
    parts = PurePosixPath(relpath).with_suffix("").parts[:-1]
    up = node.level - 1
    if up > len(parts):
        return None
    base = list(parts[: len(parts) - up] if up else parts)
    if node.module:
        base.extend(node.module.split("."))
    return ".".join(base)


def _imports_in_file(source: str, relpath: str) -> list[tuple[int, str]]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                mod = _relative_module(relpath, node)
                if mod:
                    found.append((node.lineno, mod))
            elif node.module:
                found.append((node.lineno, node.module))
    return found


def scan_tree(ctx: ScanContext) -> tuple[list[str], dict[str, list[str]]]:
    unresolved: list[str] = []
    third_party: dict[str, list[str]] = {}
    for rel in sorted(ctx.files):
        path = ctx.root / rel
        try:
            source = path.read_text(encoding="utf-8-sig")
        except OSError as error:
            unresolved.append(f"{rel}:0: unreadable ({error})")
            continue
        for lineno, module in _imports_in_file(source, rel):
            kind, detail = _resolve_absolute(ctx, module)
            if kind == "unresolved":
                unresolved.append(f"{rel}:{lineno}: {module!r} -> {detail!r}")
            elif kind == "third_party":
                third_party.setdefault(detail, []).append(f"{rel}:{lineno}: {module!r}")
    return unresolved, third_party


def _git_names(root: Path, rev: str, prefix: str) -> set[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "-r", "--name-only", rev, "--", prefix],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return set()
    return {line.strip() for line in proc.stdout.splitlines() if line.strip().endswith(".py")}


def _moved_prefixes(root: Path) -> set[str]:
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "diff",
            "--name-status",
            UPSTREAM_PEEL_235,
            UPSTREAM_PEEL_236,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    prefixes: set[str] = set()
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        status, path = line.split("\t", 1)[0], line.split("\t", 1)[-1]
        if status.startswith("R"):
            old_path = line.split("\t")[1]
            prefixes.add(str(PurePosixPath(old_path).parent))
        elif status in {"D", "A", "M"} and "/" in path:
            prefixes.add(str(PurePosixPath(path).parent))
    return {p for p in prefixes if p and not p.startswith(".")}


_MCP_SDK_IMPORT = re.compile(r"^\s*(?:from\s+mcp(?:\.\w+)*\s+import|import\s+mcp(?:\.\w+)*\b)")
_MCP_PATH_HARDEN = re.compile(
    r"sys\.path\[:\]\s*=|del\s+sys\.path\[0\]|sys\.path\.pop\(0\)|sys\.path\.remove\(",
)


def _imports_mcp_sdk(path: Path) -> bool:
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if "tools.mcp" in line:
            continue
        if _MCP_SDK_IMPORT.match(line):
            return True
    return False


def mcp_sdk_shadow_guards(root: Path) -> list[str]:
    """``tools/*.py`` entry scripts that import the SDK must not leave ``tools/`` on ``sys.path``."""
    tools = root / "tools"
    shadow = tools / "mcp"
    if not shadow.is_dir():
        return []
    errors: list[str] = []
    for path in sorted(tools.glob("*.py")):
        if not _imports_mcp_sdk(path):
            continue
        if not _MCP_PATH_HARDEN.search(path.read_text(encoding="utf-8-sig", errors="replace")):
            rel = path.relative_to(root).as_posix()
            errors.append(
                f"{rel}: imports the mcp SDK without sys.path hardening; tools/mcp/ shadows the SDK "
                "when launched by path — strip the script directory via _strip_script_directory_from_sys_path() "
                "or _ensure_release_root() before importing mcp",
            )
    return errors


def overlay_audit(ctx: ScanContext) -> tuple[list[str], list[str]]:
    """House-only files in moved dirs; unresolved imports after remap in production code."""
    root = ctx.root
    upstream = _git_ls_files_at_rev(root, UPSTREAM_PEEL_236)
    current = set(_git_ls_files(root))
    house_only = sorted(current - upstream)
    moved_prefixes = _moved_prefixes(root)
    house_strays = [
        p
        for p in house_only
        if not p.startswith("tests/")
        and any(p.startswith(prefix + "/") or p == prefix for prefix in moved_prefixes)
        and "Generated by scripts/move/generate_shims.py"
        not in (root / p).read_text(encoding="utf-8-sig", errors="replace")[:500]
    ]
    bad_imports: list[str] = []
    removed_upstream = _removed_modules_between(root)
    for rel in ctx.files:
        source = (root / rel).read_text(encoding="utf-8-sig")
        for lineno, module in _imports_in_file(source, rel):
            remapped = _remapped(module)
            if remapped in removed_upstream or any(
                remapped.startswith(r + ".") for r in removed_upstream
            ):
                if _module_path(ctx, remapped) is None:
                    bad_imports.append(f"{rel}:{lineno}: {module!r} remaps to removed {remapped!r}")
            kind, _ = _resolve_absolute(ctx, module)
            if kind == "unresolved":
                bad_imports.append(f"{rel}:{lineno}: unresolved after remap {module!r}")
    return house_strays, bad_imports


def _git_ls_files_at_rev(root: Path, rev: str) -> set[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "-r", "--name-only", rev],
        capture_output=True,
        text=True,
        check=True,
    )
    return {line.strip() for line in proc.stdout.splitlines() if line.strip().endswith(".py")}


def _removed_modules_between(root: Path) -> set[str]:
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "diff",
            "--name-status",
            UPSTREAM_PEEL_235,
            UPSTREAM_PEEL_236,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    removed: set[str] = set()
    for line in proc.stdout.splitlines():
        if not line.startswith("D\t"):
            continue
        path = line[2:].strip()
        if not path.endswith(".py"):
            continue
        parts = PurePosixPath(path).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        removed.add(".".join(parts))
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--include-tests", action="store_true")
    parser.add_argument("--overlay-audit", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    ctx = ScanContext.build(root, include_tests=args.include_tests)
    unresolved, third_party = scan_tree(ctx)
    print(f"=== First-party unresolved imports ({'with tests' if args.include_tests else 'production only'}) ===")
    if unresolved:
        for line in unresolved:
            print(line)
    else:
        print("(none)")
    print(f"\n=== Third-party imports ({len(third_party)} distinct roots, not failures) ===")
    for mod in sorted(third_party)[:40]:
        print(f"  {mod}: {len(third_party[mod])} site(s)")
    if len(third_party) > 40:
        print(f"  ... and {len(third_party) - 40} more")
    shadow_errors = mcp_sdk_shadow_guards(root)
    print("\n=== tools/*.py MCP launch scripts without mcp SDK shadow guards ===")
    if shadow_errors:
        for line in shadow_errors:
            print(f"  {line}")
    else:
        print("(none)")
    failures = list(unresolved) + list(shadow_errors)
    if args.overlay_audit:
        print("\n=== Overlay audit (house vs upstream v0.23.6) ===")
        house_strays, bad_imports = overlay_audit(ctx)
        print("House-only .py under upstream-moved directories (non-shim):")
        if house_strays:
            for path in house_strays:
                print(f"  {path}")
        else:
            print("  (none)")
        print("Imports targeting modules removed in v0.23.6 without a house replacement:")
        if bad_imports:
            for line in bad_imports:
                print(line)
        else:
            print("  (none)")
        failures = sorted(set(failures) | set(bad_imports))
    if failures:
        print(f"\nFAIL: {len(failures)} house import/shadow violation(s)")
        return 1
    print("\nOK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())