"""Regression: v0.23.6 environments→terminal_backends move must not break house MCP / pd_one imports."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

from hermes_agent.compat.finder import Finder, current_name
from hermes_agent.compat.moves import MOVES
from scripts.ci.scan_unresolved_imports import ScanContext, _imports_in_file, _resolve_absolute

REPO = Path(__file__).resolve().parents[2]
_MCP_CONFIG = REPO / "tools/mcp/config.py"
_PD_ONE_OPS = REPO / "tools/pd_one_ops"
_SCAN_CTX = ScanContext.build(REPO, include_tests=False)


def _absolute_import_modules(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8-sig")
    relpath = path.relative_to(REPO).as_posix()
    return sorted({mod for _, mod in _imports_in_file(source, relpath)})


def _assert_first_party_imports_resolve(paths: list[Path]) -> None:
    for path in paths:
        for module in _absolute_import_modules(path):
            if module.split(".", 1)[0] not in _SCAN_CTX.first_party:
                continue
            kind, detail = _resolve_absolute(_SCAN_CTX, module)
            assert kind != "unresolved", f"{path}: {module!r} -> {detail!r}"


def test_tools_mcp_config_first_party_imports_resolve():
    _assert_first_party_imports_resolve([_MCP_CONFIG])


def test_pd_one_ops_first_party_imports_resolve():
    ops_sources = sorted(_PD_ONE_OPS.glob("*.py"))
    assert ops_sources, "expected pd_one_ops package modules"
    _assert_first_party_imports_resolve(ops_sources)


def test_terminal_backends_dbus_session_env_imports():
    mod = importlib.import_module("terminal_backends.dbus_session_env")
    assert callable(mod.mcp_safe_dbus_session_bus_address)
    assert callable(mod.ensure_user_dbus_session_in_environ)


def test_compat_old_dbus_session_env_path(monkeypatch):
    for name in list(sys.modules):
        if name == "tools.environments.dbus_session_env" or name.startswith("terminal_backends.dbus_session_env"):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(
        sys,
        "meta_path",
        [Finder(MOVES), *(f for f in sys.meta_path if not isinstance(f, Finder))],
    )
    old = importlib.import_module("tools.environments.dbus_session_env")
    new = importlib.import_module("terminal_backends.dbus_session_env")
    assert old is new
    assert current_name("tools.environments.dbus_session_env", MOVES) == "terminal_backends.dbus_session_env"