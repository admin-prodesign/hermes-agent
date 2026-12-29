"""Guard tests for the ffa34885 portal review. Each case failed on that head."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway.platforms.api_server_portal_listener import portal_only_bind_refusal, portal_only_denial
from gateway.platforms.api_server_portal_identity import CallerIdentity, restore_caller
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from tools.calls import handle_function_call
from tools.portal_allowlist import activate_portal_allowlist, clear_portal_allowlist, portal_tool_refusal
from tools.portal_company_reads import portal_sheets_get_range, set_portal_company_read_backends


EMP_A = "emp-alice"
MM_A = "mmAliceUserId000000000001"
SHEET = "sheetDriveId01"


def test_stamped_agent_refuses_without_context_and_lookup_errors_refuse(monkeypatch):
    clear_portal_allowlist()
    restore_caller(None)
    agent = SimpleNamespace(_portal_allowlist=frozenset({"web_search"}))
    assert portal_tool_refusal("terminal", agent)
    assert portal_tool_refusal("web_search", agent) is None

    def boom():
        raise RuntimeError("caller lookup failed")

    monkeypatch.setattr("gateway.platforms.api_server_portal_identity.current_caller", boom)
    assert portal_tool_refusal("terminal")


def test_portal_turn_scope_reset_is_exception_safe():
    from gateway.platforms.api_server_portal_identity import current_caller
    from gateway.session_context import clear_session_vars, set_session_vars

    restore_caller(CallerIdentity(employee_id=EMP_A, mattermost_user_id=MM_A))
    activate_portal_allowlist({})
    tokens = set_session_vars(platform="api_server", session_id="portal-reset")
    try:
        raise RuntimeError("turn failed")
    except RuntimeError:
        clear_session_vars(tokens)
    assert current_caller() is None
    assert portal_tool_refusal("terminal") is None


def test_artifact_tools_use_the_marker_artifact_root(tmp_path, monkeypatch):
    from gateway.platforms.api_server_artifacts import ensure_session_artifact_root
    from persistence_assembly import open_persistence, profile_scope
    from tools.portal_artifact_tools import portal_artifact_write

    store = open_persistence(profile_scope(), eager=True)
    try:
        store.sessions.create(NewSession(
            session_id=SessionId("tip-session"), source="api_server",
            model_config={"_pd_portal_owner": {"employee_id": EMP_A, "artifact_session_id": "root-session"}}))
    finally:
        store.close()
    restore_caller(CallerIdentity(employee_id=EMP_A, mattermost_user_id=MM_A))
    activate_portal_allowlist({})
    monkeypatch.setattr(
        "tools.portal_artifact_tools.get_session_env",
        lambda name, default="": "tip-session" if name == "HERMES_SESSION_ID" else default,
    )
    try:
        written = json.loads(portal_artifact_write("kept.md", "kept"))
        assert written["success"] is True
        root = ensure_session_artifact_root(EMP_A, "root-session")
        assert (root / "kept.md").read_text(encoding="utf-8") == "kept"
        tip = Path(os.environ.get("HERMES_HOME", "")) 
        assert not (tip / "artifacts" / "portal-sessions" / EMP_A / "tip-session" / "kept.md").exists()
    finally:
        restore_caller(None)
        clear_portal_allowlist()


def test_explicit_narrowing_refuses_dispatch_and_portal_toolsets_stay_unlisted():
    from tools.toolsets import UNLISTED_TOOLSETS, _get_platform_tools, resolve_toolset

    config = {"platform_toolsets": {"api_server": ["web"]}}
    activate_portal_allowlist(config)
    from gateway.portal_turn_scope import narrowed_portal_allowlist
    from tools.portal_allowlist import _active
    _active.set(narrowed_portal_allowlist(config))
    try:
        refused = json.loads(handle_function_call("portal_artifact_write", {"path": "a.md", "content": "x"}))
        assert "not available on a scoped portal turn" in str(refused.get("error") or refused)
        assert "portal_artifact_write" not in narrowed_portal_allowlist(config)
    finally:
        clear_portal_allowlist()
    assert "portal_artifacts" in UNLISTED_TOOLSETS
    assert "portal_company_reads" in UNLISTED_TOOLSETS
    mattermost = _get_platform_tools({}, "mattermost")
    assert "portal_artifacts" not in mattermost
    assert "portal_artifact_write" not in resolve_toolset("hermes-mattermost")
    assert "portal_sheets_get_range" not in resolve_toolset("hermes-api-server")


@pytest.mark.parametrize("raw", [[], ["default"], "default", {"pdone": True}, ""])
def test_malformed_portal_only_profiles_fail_closed(raw):
    adapter = SimpleNamespace(config=SimpleNamespace(extra={"portal_only_profiles": raw}), _host="127.0.0.1")
    assert portal_only_bind_refusal(adapter)
    denied = portal_only_denial(adapter, SimpleNamespace(path="/api/sessions", method="GET"))
    assert denied is not None and denied.status == 404
    health = portal_only_denial(adapter, SimpleNamespace(path="/health", method="GET"))
    assert health is None


def test_absent_portal_only_profiles_stay_off():
    adapter = SimpleNamespace(config=SimpleNamespace(extra={}), _host="127.0.0.1")
    assert portal_only_bind_refusal(adapter) is None
    assert portal_only_denial(adapter, SimpleNamespace(path="/api/sessions", method="GET")) is None


def test_portal_titles_are_not_unique(tmp_path):
    from persistence_assembly import open_persistence, profile_scope

    store = open_persistence(profile_scope(), eager=True)
    try:
        for session_id in ("portal-one", "portal-two"):
            store.sessions.create(NewSession(
                session_id=SessionId(session_id), source="api_server",
                model_config={"_pd_portal_owner": {"employee_id": EMP_A, "artifact_session_id": session_id}}))
            store.sessions.set_title(SessionId(session_id), "New chat")
        assert store.sessions.get_title(SessionId("portal-one")) == "New chat"
        assert store.sessions.get_title(SessionId("portal-two")) == "New chat"
    finally:
        store.close()
    db = Path(tmp_path)  # store lives under the test HERMES_HOME
    del db
    from hermes_constants import get_hermes_home
    conn = sqlite3.connect(Path(get_hermes_home()) / "state.db")
    try:
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'idx_sessions_title_unique'").fetchone()
        assert sql and "_pd_portal_owner" in sql[0]
        portal = conn.execute(
            "SELECT name FROM sqlite_master WHERE name = 'idx_sessions_portal_title_unique'").fetchone()
        assert portal is None
    finally:
        conn.close()
    store = open_persistence(profile_scope(), eager=True)
    store.close()
    conn = sqlite3.connect(Path(get_hermes_home()) / "state.db")
    try:
        again = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'idx_sessions_title_unique'").fetchone()
        assert again == sql
    finally:
        conn.close()


