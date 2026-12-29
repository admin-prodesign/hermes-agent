"""Parity portal turns match a Mattermost DM only behind the opt-in switch."""

from __future__ import annotations

import json
import os
from pathlib import Path

from gateway.platforms.api_server_portal_identity import PortalTurnRefused
from gateway.portal_turn_scope import bind_portal_turn_scope, reset_portal_turn_scope
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from tools.calls import handle_function_call
from tools.portal_mcp_identity import bind_mcp_identity
from tools.registry import registry


EMP = "emp-alice"
MM = "mmAliceUserId000000000001"


def _config(home: Path, *, parity: bool) -> dict:
    api = {
        "require_caller_identity": True,
        "pd_one_policy_bridge": True,
        "pd_one_hermes_policy_root": str(home),
        "pd_one_policy_cache_users": str(home / "policy-cache" / "mattermost" / "users"),
    }
    if parity:
        api["pd_one_portal_dm_parity"] = True
    return {
        "platforms": {"api_server": api},
        "mattermost": {"pd_one_channel_scopes": {
            "_default": {"agent_id": "employee-dm", "name": "Employee DM"},
        }},
    }


def _policy(home: Path, *, admin: bool = False) -> None:
    cache = home / "policy-cache" / "mattermost" / "users"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{MM}.json").write_text(json.dumps({
        "found": True, "active": True, "decision": "allow_dm",
        "mattermostUserId": MM, "roles": ["admin"] if admin else ["employee"],
    }), encoding="utf-8")


def _session(store, session_id: str) -> None:
    store.sessions.create(NewSession(
        session_id=SessionId(session_id), source="api_server",
        model_config={"_pd_portal_owner": {
            "employee_id": EMP, "artifact_session_id": session_id,
            "mattermost_user_id": MM}}))


def test_parity_off_keeps_the_strict_allowlist(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _session(store, "strict-turn")
        scope = bind_portal_turn_scope(store, "strict-turn", _config(home, parity=False), platform="api_server")
        assert scope is not None and scope.parity is False
        refused = json.loads(handle_function_call("terminal", {"command": "ls"}))
        assert "not available on a scoped portal turn" in str(refused.get("error") or refused)
    finally:
        reset_portal_turn_scope()
        store.close()


def test_parity_fails_closed_without_host_gates(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: False)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _session(store, "parity-closed")
        try:
            bind_portal_turn_scope(store, "parity-closed", _config(home, parity=True), platform="api_server")
        except PortalTurnRefused as exc:
            assert "host gates" in str(exc)
        else:
            raise AssertionError("parity turn started without host gates")
    finally:
        reset_portal_turn_scope()
        store.close()


def test_non_admin_parity_matches_dm_denials_and_confines_files(tmp_path, monkeypatch):
    from gateway.pd_one_dm_identity import current_dm_authority
    from gateway.pd_one_channel_scopes import resolve_pd_one_channel_scope
    from persistence_assembly import open_persistence, profile_scope
    from tools.pd_one_safe_ops import session_destination_allows_private_hr

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _session(store, "parity-dm")
        scope = bind_portal_turn_scope(store, "parity-dm", _config(home, parity=True), platform="api_server")
        assert scope is not None and scope.parity and scope.mattermost_user_id == MM
        authority = current_dm_authority()
        assert authority is not None and authority.parity and authority.chat_type == "dm"
        assert authority.user_id == MM
        resolved = resolve_pd_one_channel_scope(_config(home, parity=True), "api_server", "", user_id="")
        assert resolved is not None and resolved.get("agent_id") == "employee-dm"
        assert session_destination_allows_private_hr() is False
        for tool in ("terminal", "execute_code", "cronjob_manage", "process_manage", "computer_use"):
            refused = json.loads(handle_function_call(tool, {"command": "ls"}))
            assert "not available" in str(refused.get("error") or refused), tool
        outside = home / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        denied = registry.dispatch("read_file", {"path": str(outside)})
        assert "not available on this portal turn" in str(denied)
        link = scope.artifact_root / "escape.txt"
        link.symlink_to(outside)
        escaped = registry.dispatch("read_file", {"path": str(link)})
        assert "not available on this portal turn" in str(escaped)
        kept = scope.artifact_root / "note.txt"
        kept.write_text("ok", encoding="utf-8")
        allowed = registry.dispatch("read_file", {"path": str(kept)})
        assert "ok" in str(allowed)
        rewritten = bind_mcp_identity(
            "mcp__pdone_safe_ops__pd_one_drive_acl_authorize",
            {"requester_user_id": "someone-else", "username": "bob", "ticket": "T-1", "origin_channel_id": "chan"})
        assert rewritten["requester_user_id"] == MM
        assert rewritten["sender_id"] == MM
        assert "username" not in rewritten and "ticket" not in rewritten and "origin_channel_id" not in rewritten
        sheets = json.loads(handle_function_call("portal_sheets_get_range", {"spreadsheet_id": "x", "range": "A1"}))
        assert "not used on a parity portal turn" in str(sheets.get("error") or sheets)
    finally:
        reset_portal_turn_scope()
        store.close()


def test_parity_recall_includes_own_mattermost_dm_only(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools.session_search_portal import bind_portal_recall, portal_recall_blocks, reset_portal_recall

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    token = None
    try:
        _session(store, "parity-recall")
        store.sessions.create(NewSession(
            session_id=SessionId("mm-own"), source="mattermost", user_id=MM, chat_type="dm", chat_id="dm-alice"))
        store.sessions.create(NewSession(
            session_id=SessionId("mm-other"), source="mattermost", user_id="mmOtherUserId00000000002",
            chat_type="dm", chat_id="dm-bob"))
        bind_portal_turn_scope(store, "parity-recall", _config(home, parity=True), platform="api_server")
        token = bind_portal_recall(EMP)
        assert portal_recall_blocks(store, "mm-own") is False
        assert portal_recall_blocks(store, "mm-other") is True
        assert portal_recall_blocks(store, "parity-recall") is False
    finally:
        if token is not None:
            reset_portal_recall(token)
        reset_portal_turn_scope()
        store.close()


def test_parity_refuses_a_missing_mattermost_id(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    home = Path(os.environ["HERMES_HOME"])
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        store.sessions.create(NewSession(
            session_id=SessionId("parity-noid"), source="api_server",
            model_config={"_pd_portal_owner": {
                "employee_id": EMP, "artifact_session_id": "parity-noid"}}))
        try:
            bind_portal_turn_scope(store, "parity-noid", _config(home, parity=True), platform="api_server")
        except PortalTurnRefused as exc:
            assert "not authorized" in str(exc)
        else:
            raise AssertionError("parity turn started without a Mattermost id")
    finally:
        reset_portal_turn_scope()
        store.close()


def test_parity_confines_spill_skills_and_a_stamped_child(tmp_path, monkeypatch):
    from gateway.portal_turn_scope import stamp_portal_agent
    from persistence_assembly import open_persistence, profile_scope
    from tools.results import maybe_persist_tool_result

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _session(store, "parity-child")
        scope = bind_portal_turn_scope(store, "parity-child", _config(home, parity=True), platform="api_server")
        skill = home / "skills" / "demo" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("skill-body", encoding="utf-8")
        viewed = registry.dispatch("read_file", {"path": str(skill)})
        assert "skill-body" in str(viewed)
        finance = Path.home() / ".openclaw" / "workspace-finance" / "ledger.txt"
        denied = registry.dispatch("read_file", {"path": str(finance)})
        assert "not available on this portal turn" in str(denied)
        spilled = maybe_persist_tool_result("x" * 200, "web_extract", "call-spill", threshold=10)
        assert "spillover" in spilled
        spill_path = next(scope.scratch_root.joinpath("spillover").glob("*.txt"))
        assert spill_path.is_file()
        other = home / "portal-scratch" / "emp-bob" / "other" / "spillover"
        other.mkdir(parents=True)
        foreign = other / "leak.txt"
        foreign.write_text("nope", encoding="utf-8")
        leaked = registry.dispatch("read_file", {"path": str(foreign)})
        assert "not available on this portal turn" in str(leaked)
        child = type("Child", (), {})()
        stamp_portal_agent(child)
        reset_portal_turn_scope()
        from gateway.portal_turn_scope import note_portal_dispatch_agent
        note_portal_dispatch_agent(child)
        refused = json.loads(handle_function_call("terminal", {"command": "ls"}))
        assert "not available" in str(refused.get("error") or refused)
        outside_path = home / "outside-child.txt"
        outside_path.write_text("child-secret", encoding="utf-8")
        note_portal_dispatch_agent(child)
        outside = handle_function_call("read_file", {"path": str(outside_path)})
        assert "not available on this portal turn" in str(outside)
        assert "child-secret" not in str(outside)
        reset_portal_turn_scope()
        from tools.portal_allowlist import portal_tool_refusal
        unbound = portal_tool_refusal("terminal", child)
        assert unbound is not None and "not available on this portal turn" in unbound
    finally:
        reset_portal_turn_scope()
        store.close()


def test_parity_confines_browser_vision_and_local_mcp_paths(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools.portal_file_confine import confine_tool_call

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _session(store, "parity-indirect")
        bind_portal_turn_scope(store, "parity-indirect", _config(home, parity=True), platform="api_server")
        outside = home / "vision-secret.png"
        outside.write_bytes(b"png")
        assert "not available" in str(confine_tool_call("vision_analyze", {"image_path": str(outside)}))
        assert "file URLs" in str(confine_tool_call("browser_navigate", {"url": "file:///etc/passwd"}))
        assert "private URLs" in str(confine_tool_call("browser_navigate", {"url": "http://127.0.0.1/"}))
        assert "not available" in str(confine_tool_call(
            "mcp__pdone_safe_ops__pd_one_xlsx_workbook_inspect", {}))
    finally:
        reset_portal_turn_scope()
        store.close()


def test_non_admin_portal_matches_mattermost_dm_denials(tmp_path, monkeypatch):
    from gateway.session_context import clear_session_vars, set_session_vars
    from persistence_assembly import open_persistence, profile_scope
    from tools.portal_allowlist import portal_tool_refusal

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    denied = ("terminal", "execute_code", "cronjob", "process", "computer_use")
    allowed = ("web_search", "read_file", "session_search")
    tokens = set_session_vars(
        platform="mattermost", chat_id="dm-alice", chat_type="dm", user_id=MM)
    try:
        mattermost = {tool: portal_tool_refusal(tool) for tool in denied + allowed}
    finally:
        clear_session_vars(tokens)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _session(store, "parity-match")
        bind_portal_turn_scope(store, "parity-match", _config(home, parity=True), platform="api_server")
        portal = {tool: portal_tool_refusal(tool) for tool in denied + allowed}
    finally:
        reset_portal_turn_scope()
        store.close()
    for tool in denied:
        assert mattermost[tool] is None
        assert portal[tool] is not None and "not available" in portal[tool]
    for tool in allowed:
        assert mattermost[tool] is None and portal[tool] is None


def test_mattermost_private_hr_still_requires_mattermost(monkeypatch):
    from gateway.pd_one_dm_identity import current_dm_authority
    from gateway.session_context import set_session_vars
    from tools.pd_one_safe_ops import session_destination_allows_private_hr

    from gateway.session_context import clear_session_vars
    tokens = set_session_vars(platform="api_server", chat_id="portal", user_id=MM)
    try:
        assert current_dm_authority() is None
        assert session_destination_allows_private_hr() is False
    finally:
        clear_session_vars(tokens)
