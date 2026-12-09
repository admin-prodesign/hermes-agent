"""Regression: upstream overlay drift guards must stay wired and cover nested house trees."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

from hermes_agent.compat.finder import Finder, current_name
from hermes_agent.compat.moves import MOVES
from scripts.ci.check_house_overlay import check_house_overlay
from scripts.ci.scan_platform_enum_attrs import scan_platform_enum_attrs
from scripts.ci.scan_unresolved_imports import (
    ScanContext,
    _imports_in_file,
    _resolve_absolute,
    mcp_sdk_shadow_guards,
    scan_tree,
)

REPO = Path(__file__).resolve().parents[2]
_MCP_CHILD_ENV = REPO / "tools/mcp/transport.py"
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


def test_tools_mcp_transport_first_party_imports_resolve():
    """v1.0.0 moved ``_build_safe_env`` out of ``tools/mcp/config.py`` into transport."""
    _assert_first_party_imports_resolve([_MCP_CHILD_ENV])


def test_pd_one_ops_first_party_imports_resolve_recursively():
    ops_sources = sorted(_PD_ONE_OPS.rglob("*.py"))
    assert ops_sources, "expected pd_one_ops package modules"
    assert any(p.parent != _PD_ONE_OPS for p in ops_sources), "expected nested subpackages like mattermost_status"
    _assert_first_party_imports_resolve(ops_sources)


def test_production_tree_first_party_imports_resolve():
    unresolved, _ = scan_tree(_SCAN_CTX)
    assert unresolved == [], "unresolved first-party imports:\n" + "\n".join(unresolved)


def test_tools_mcp_entry_scripts_guard_against_sdk_shadowing():
    assert mcp_sdk_shadow_guards(REPO) == []


def test_house_overlay_unified_check_passes():
    results = check_house_overlay(REPO)
    failures = {k: v for k, v in results.items() if v}
    assert failures == {}, f"house overlay drift violations: {failures}"


def test_scan_platform_enum_attrs_catches_code_and_ignores_comments(tmp_path):
    (tmp_path / "gateway").mkdir()
    (tmp_path / "gateway" / "config.py").write_text(
        "from enum import Enum\nclass Platform(Enum):\n    SLACK = 'slack'\n",
        encoding="utf-8",
    )
    (tmp_path / "plugins").mkdir()
    (tmp_path / "plugins" / "ok.py").write_text(
        "# Platform.GOOGLE_CHAT in comment and 'Platform.FEISHU' in docstring\n"
        "x = Platform.SLACK\n",
        encoding="utf-8",
    )
    assert scan_platform_enum_attrs(tmp_path) == []

    (tmp_path / "gateway" / "bad.py").write_text("y = Platform.FEISHU\n", encoding="utf-8")
    violations = scan_platform_enum_attrs(tmp_path)
    assert len(violations) == 1
    assert "gateway/bad.py:1: Platform.FEISHU" in violations[0]


def test_mcp_sdk_shadow_guards_flags_unhardened_entry_script(tmp_path):
    (tmp_path / "tools" / "mcp").mkdir(parents=True)
    (tmp_path / "tools" / "unhardened_mcp.py").write_text(
        "from mcp.server.fastmcp import FastMCP\n",
        encoding="utf-8",
    )
    errors = mcp_sdk_shadow_guards(tmp_path)
    assert len(errors) == 1
    assert "tools/unhardened_mcp.py" in errors[0]
    assert "_strip_script_directory_from_sys_path" in errors[0]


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
