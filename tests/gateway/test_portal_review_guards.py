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


def test_sheets_reject_bad_ids_and_use_real_authorize_shape(monkeypatch):
    from datetime import UTC, datetime
    from tools.pd_one_ops.drive_acl_authorize import authorize, public_view
    from tools.pd_one_ops.drive_acl_common import GROUP_V1_SCHEMA, IDENTITY_SCHEMA

    monkeypatch.setattr("tools.portal_company_reads.portal_company_reads_available", lambda: True)
    now = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    identity = {
        "schema": IDENTITY_SCHEMA, "complete": True, "generatedAtUtc": now, "max_age_seconds": 1800,
        "users": {MM_A: {"mattermostUserId": MM_A, "companyEmails": ["alice@example.test"]}},
    }
    groups = {
        "schema": GROUP_V1_SCHEMA, "complete": True, "generatedAtUtc": now, "max_age_seconds": 1800,
        "groups": {},
    }
    receipt = public_view(authorize(
        SHEET, mattermost_user_id=MM_A, identity_cache=identity, group_cache=groups,
        permissions=[{"type": "user", "emailAddress": "alice@example.test", "role": "reader"}],
        file_name="Schedule",
    ), redact=True)
    assert receipt["canRead"] is True
    assert "reason" in receipt

    def authorize_backend(file_id, *, mattermost_user_id=""):
        return receipt

    def sheets(spreadsheet_id, cell_range):
        return {"values": [["a", "b"], ["c"]], "secret": "nope"}

    set_portal_company_read_backends(authorize=authorize_backend, sheets=sheets)
    restore_caller(CallerIdentity(employee_id=EMP_A, mattermost_user_id=MM_A))
    activate_portal_allowlist({"platforms": {"api_server": {"pd_one_portal_company_reads": True}}})
    try:
        bad = json.loads(portal_sheets_get_range("../etc/passwd", "A1:B2", {}))
        assert bad["success"] is False
        flagged = json.loads(portal_sheets_get_range(SHEET, "-A1:B2", {}))
        assert flagged["success"] is False
        ok = json.loads(portal_sheets_get_range(SHEET, "A1:B2", {}))
        assert ok["success"] is True
        assert ok["values"] == [["a", "b"], ["c"]]
        assert ok["row_count"] == 2 and ok["cell_count"] == 3
        assert "secret" not in ok and "data" not in ok
        denied_receipt = public_view(authorize(
            SHEET, mattermost_user_id=MM_A, identity_cache=identity, group_cache=groups,
            permissions=[], file_name="payroll",
        ), redact=True)
        set_portal_company_read_backends(
            authorize=lambda file_id, mattermost_user_id="": denied_receipt, sheets=sheets)
        denied = json.loads(portal_sheets_get_range(SHEET, "A1:B2", {}))
        assert denied["error"] == "drive ACL denied read"
        assert "sensitive" not in denied["error"] and "no_matching" not in denied["error"]
    finally:
        restore_caller(None)
        clear_portal_allowlist()
        set_portal_company_read_backends()


def test_sheets_subprocess_env_keeps_path_keyring_and_profile_home(monkeypatch):
    from tools.portal_company_reads import sheets_subprocess_env

    monkeypatch.setenv("GOG_KEYRING_PASSWORD", "keyring-secret")
    monkeypatch.setenv("PATH", "/opt/gog/bin")
    env = sheets_subprocess_env()
    assert "/opt/gog/bin" in env["PATH"]
    assert env["GOG_KEYRING_PASSWORD"] == "keyring-secret"
    assert env["HERMES_HOME"]


def test_stamped_agent_refuses_without_context_and_lookup_errors_refuse(monkeypatch):
    clear_portal_allowlist()
    restore_caller(None)
    agent = SimpleNamespace(_portal_allowlist=frozenset({"web_search"}))
    assert portal_tool_refusal("terminal", agent)
    assert portal_tool_refusal("web_search", agent) is None

    def boom():
        raise RuntimeError("caller lookup failed")

    monkeypatch.setattr("gateway.platforms.api_server_portal_identity.current_caller", boom)
    assert portal_tool_refusal("terminal") is None
    activate_portal_allowlist({})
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


def test_verify_script_requires_profile_suffix_and_timeout():
    import subprocess
    import time

    script = Path(__file__).resolve().parents[2] / "scripts" / "pd_one_portal_verify.sh"
    env = os.environ.copy()
    env.update(EMP_A="emp-alice", EMP_B="emp-bob", API_SERVER_KEY="verify-key")
    missing = subprocess.run(
        ["bash", str(script)],
        env={**env, "BASE_URL": "http://127.0.0.1:8642"},
        capture_output=True, text=True, timeout=5, check=False)
    assert missing.returncode == 2
    assert "/p/<profile>" in missing.stderr
    started = time.monotonic()
    timed = subprocess.run(
        ["bash", str(script)],
        env={
            **env,
            "BASE_URL": "http://192.0.2.1:9/p/pdone",
            "PORTAL_VERIFY_TIMEOUT": "1",
        },
        capture_output=True, text=True, timeout=8, check=False)
    assert time.monotonic() - started < 6
    assert timed.returncode != 0


def test_gateway_run_imports_when_aiohttp_is_missing(tmp_path):
    import subprocess
    import sys

    shadow = tmp_path / "shadow" / "aiohttp"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("raise ImportError('aiohttp is not in this release')\n", encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(shadow.parent)
    result = subprocess.run(
        [sys.executable, "-c", "import gateway.run"],
        cwd=Path(__file__).resolve().parents[2], env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_portal_turn_scope_reset_clears_allowlist_after_one_reset():
    from gateway.platforms.api_server_portal_identity import current_caller
    from gateway.portal_turn_scope import (
        bind_portal_turn_scope, current_portal_turn_scope, reset_portal_turn_scope)
    from persistence_assembly import open_persistence, profile_scope
    from tools.portal_allowlist import current_portal_allowlist

    home = Path(os.environ["HERMES_HOME"])
    _write_policy(home)
    store = open_persistence(profile_scope(), eager=True)
    try:
        store.sessions.create(NewSession(
            session_id=SessionId("portal-reset-once"), source="api_server",
            model_config={"_pd_portal_owner": {
                "employee_id": EMP_A, "artifact_session_id": "portal-reset-once",
                "mattermost_user_id": MM_A}}))
        bind_portal_turn_scope(store, "portal-reset-once", _scoped_config(home), platform="api_server")
    finally:
        store.close()
    assert current_portal_turn_scope() is not None
    assert current_caller() is not None
    assert current_portal_allowlist() is not None
    reset_portal_turn_scope()
    assert current_portal_turn_scope() is None
    assert current_caller() is None
    assert current_portal_allowlist() is None
    assert portal_tool_refusal("terminal") is None


def test_stamped_agent_rebinds_dispatch_and_is_never_unstamped():
    from gateway.portal_turn_scope import (
        bind_portal_turn_scope, current_portal_turn_scope, note_portal_dispatch_agent,
        release_portal_dispatch_rebind, reset_portal_turn_scope, stamp_portal_agent)
    from persistence_assembly import open_persistence, profile_scope
    from tools.context import tool_dispatch_refusal
    from tools.portal_artifact_tools import portal_artifact_write

    home = Path(os.environ["HERMES_HOME"])
    _write_policy(home)
    store = open_persistence(profile_scope(), eager=True)
    try:
        store.sessions.create(NewSession(
            session_id=SessionId("portal-stamp"), source="api_server",
            model_config={"_pd_portal_owner": {
                "employee_id": EMP_A, "artifact_session_id": "portal-stamp",
                "mattermost_user_id": MM_A}}))
        bind_portal_turn_scope(store, "portal-stamp", _scoped_config(home), platform="api_server")
    finally:
        store.close()
    agent = SimpleNamespace()
    stamp_portal_agent(agent)
    ordinary = SimpleNamespace()
    reset_portal_turn_scope()
    stamp_portal_agent(agent)
    stamp_portal_agent(ordinary)
    assert isinstance(agent._portal_allowlist, frozenset)
    assert not hasattr(ordinary, "_portal_allowlist")
    assert current_portal_turn_scope() is None
    assert tool_dispatch_refusal("terminal", agent)[0]
    note_portal_dispatch_agent(agent)
    written = json.loads(portal_artifact_write("stamp.md", "kept"))
    release_portal_dispatch_rebind()
    assert written["success"] is True
    assert (home / "artifacts" / "portal-sessions" / EMP_A / "portal-stamp" / "stamp.md").read_text() == "kept"
    assert current_portal_turn_scope() is None


def test_stored_mattermost_id_is_reauthorized_and_missing_match_stays_empty():
    from gateway.portal_turn_scope import bind_portal_turn_scope, current_portal_turn_scope, reset_portal_turn_scope
    from persistence_assembly import open_persistence, profile_scope
    from tools.portal_company_reads import _bound_mattermost_id

    home = Path(os.environ["HERMES_HOME"])
    _write_policy(home)
    store = open_persistence(profile_scope(), eager=True)
    try:
        store.sessions.create(NewSession(
            session_id=SessionId("portal-mm"), source="api_server",
            model_config={"_pd_portal_owner": {
                "employee_id": "portal-alice", "artifact_session_id": "portal-mm",
                "mattermost_user_id": MM_A}}))
        scope = bind_portal_turn_scope(store, "portal-mm", _scoped_config(home), platform="api_server")
        assert scope is not None and scope.mattermost_user_id == MM_A
        assert _bound_mattermost_id() == MM_A
        reset_portal_turn_scope()
        store.sessions.create(NewSession(
            session_id=SessionId("portal-miss"), source="api_server",
            model_config={"_pd_portal_owner": {
                "employee_id": "nobody", "artifact_session_id": "portal-miss"}}))
        missed = bind_portal_turn_scope(
            store, "portal-miss", _scoped_config(home, bridge=False), platform="api_server")
        assert missed is not None and missed.mattermost_user_id == ""
        assert _bound_mattermost_id() == ""
        reset_portal_turn_scope()
        try:
            bind_portal_turn_scope(store, "portal-miss", _scoped_config(home), platform="api_server")
        except Exception as exc:
            assert "not authorized" in str(exc)
        else:
            raise AssertionError("bridge-on turn accepted a missing policy match")
    finally:
        reset_portal_turn_scope()
        store.close()
    assert current_portal_turn_scope() is None


def _scoped_config(home: Path, *, bridge: bool = True) -> dict:
    return {"platforms": {"api_server": {
        "require_caller_identity": True,
        "pd_one_policy_bridge": bridge,
        "pd_one_hermes_policy_root": str(home),
        "pd_one_policy_cache_users": str(home / "policy-cache" / "mattermost" / "users"),
        "pd_one_portal_company_reads": True,
    }}}


def _write_policy(home: Path) -> None:
    cache = home / "policy-cache" / "mattermost" / "users"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{MM_A}.json").write_text(json.dumps({
        "found": True, "active": True, "decision": "allow_dm",
        "mattermostUserId": MM_A, "mattermostEmail": "alice@example.test",
    }), encoding="utf-8")
