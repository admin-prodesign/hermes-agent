"""Round-2 portal DM parity guards."""

from __future__ import annotations

import json
import os
from pathlib import Path

from gateway.portal_turn_scope import bind_portal_turn_scope, reset_portal_turn_scope
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from tools.portal_allowlist import portal_tool_refusal
from tools.portal_file_confine import confine_tool_call
from tools.registry import registry

EMP = "emp-alice"
MM = "mmAliceUserId0000000000001"
OTHER = "mmOtherUserId0000000000002"


def _config(home: Path) -> dict:
    return {
        "platforms": {"api_server": {
            "require_caller_identity": True,
            "pd_one_policy_bridge": True,
            "pd_one_hermes_policy_root": str(home),
            "pd_one_policy_cache_users": str(home / "policy-cache" / "mattermost" / "users"),
            "pd_one_portal_dm_parity": True,
        }},
        "mattermost": {"pd_one_channel_scopes": {
            "_default": {"agent_id": "employee-dm", "name": "Employee DM"},
        }},
    }


def _policy(home: Path) -> None:
    cache = home / "policy-cache" / "mattermost" / "users"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{MM}.json").write_text(json.dumps({
        "found": True, "active": True, "decision": "allow_dm",
        "mattermostUserId": MM, "roles": ["employee"],
    }), encoding="utf-8")


def _bind(store, home: Path, session_id: str):
    store.sessions.create(NewSession(
        session_id=SessionId(session_id), source="api_server",
        model_config={"_pd_portal_owner": {
            "employee_id": EMP, "artifact_session_id": session_id,
            "mattermost_user_id": MM}}))
    return bind_portal_turn_scope(store, session_id, _config(home), platform="api_server")


def test_browser_and_code_tools_are_refused_for_non_admins(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-browser")
        for name in (
            "browser_exec", "browser_cdp", "browser_dialog", "browser_vault",
            "browser_navigate", "execute_code", "computer_use",
        "terminal", "process_manage",
        ):
            refusal = portal_tool_refusal(name)
            assert refusal and "not available" in refusal, name
        assert portal_tool_refusal("web_search") is None
        assert portal_tool_refusal("read_file") is None
        outside = home / "vision-secret.png"
        outside.write_bytes(b"png")
        assert "not available" in str(confine_tool_call(
            "vision_analyze", {"image_path": str(outside)}))
    finally:
        reset_portal_turn_scope()
        store.close()


def test_omitted_optional_paths_dispatch_without_injected_directories(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    monkeypatch.setattr("tools.portal_file_confine.public_url_refusal", lambda url: None)
    seen: dict[str, dict] = {}

    def _capture(name: str):
        def _handler(args, **kwargs):
            seen[name] = dict(args)
            return json.dumps({"ok": True, "tool": name})
        return _handler

    tools = {
        "text_to_speech": {"text": {"type": "string"}, "output_path": {"type": "string"}},
        "image_generate": {"prompt": {"type": "string"}},
        "vision_analyze": {"image_url": {"type": "string"}, "question": {"type": "string"}},
        "video_analyze": {"video_url": {"type": "string"}, "question": {"type": "string"}},
        "search_files": {"pattern": {"type": "string"}, "path": {"type": "string"}},
        "mcp__pdone_safe_ops__pd_one_sheets_append": {
            "values_json": {"type": "string"}, "receipt": {"type": "string"},
        },
        "mcp__pdone_safe_ops__pd_one_xlsx_workbook_inspect": {
            "input_paths": {"type": "array"}, "preview_input": {"type": "string"},
        },
    }
    for name, properties in tools.items():
        registry.register(
            name=name, toolset="parity-round2",
            schema={"name": name, "parameters": {"type": "object", "properties": properties}},
            handler=_capture(name), override=True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        scope = _bind(store, home, "parity-omitted")
        values = scope.artifact_root / "values.json"
        values.write_text("[]", encoding="utf-8")
        workbook = scope.artifact_root / "book.xlsx"
        workbook.write_bytes(b"xlsx")
        assert "ok" in str(registry.dispatch("text_to_speech", {"text": "hello"}))
        assert "output_path" not in seen["text_to_speech"]
        assert "ok" in str(registry.dispatch("image_generate", {"prompt": "dot"}))
        assert "output_path" not in seen["image_generate"]
        assert "ok" in str(registry.dispatch(
            "vision_analyze", {"image_url": "https://example.com/a.png", "question": "what"}))
        assert "image_path" not in seen["vision_analyze"]
        assert "ok" in str(registry.dispatch(
            "video_analyze", {"video_url": "https://example.com/a.mp4", "question": "what"}))
        assert "video_path" not in seen["video_analyze"] and "path" not in seen["video_analyze"]
        assert "ok" in str(registry.dispatch("search_files", {"pattern": "note"}))
        assert seen["search_files"]["path"] == str(scope.artifact_root.resolve())
        assert "ok" in str(registry.dispatch(
            "mcp__pdone_safe_ops__pd_one_sheets_append", {"values_json": str(values)}))
        assert "receipt" not in seen["mcp__pdone_safe_ops__pd_one_sheets_append"]
        assert "ok" in str(registry.dispatch(
            "mcp__pdone_safe_ops__pd_one_xlsx_workbook_inspect",
            {"input_paths": [str(workbook)]}))
        assert "preview_input" not in seen["mcp__pdone_safe_ops__pd_one_xlsx_workbook_inspect"]
        cad = {"input_path": str(workbook)}
        refusal = confine_tool_call(
            "mcp__pdone_safe_ops__pd_one_python_cad_stack_status", cad,
            {"parameters": {"properties": {"input_path": {"type": "string"}}}})
        assert refusal and "not available" in refusal
        pattern = confine_tool_call(
            "mcp__pdone_safe_ops__pd_one_local_file_search",
            {"patterns": ["*.env"]},
            {"parameters": {"properties": {"paths": {}, "patterns": {}}}})
        assert pattern and "not available" in pattern
    finally:
        reset_portal_turn_scope()
        store.close()


def test_ticket_ledger_uses_the_profile_jsonl_without_safe_ops_import(tmp_path, monkeypatch):
    from gateway.portal_pdapp_bridge import _ledger_path, ticket_belongs_to
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    from persistence_assembly import open_persistence, profile_scope
    from tools.portal_mcp_identity import bind_mcp_identity

    profile = tmp_path / "profiles" / "pdone"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(profile))
    home_token = set_hermes_home_override(profile)
    _policy(profile)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    ledger = profile / "legacy-openclaw" / "workspace" / "state" / "admin-approval-tickets.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_bytes(
        b"\xef\xbb\xbf"
        + json.dumps({
            "event": "draft_created",
            "ticket_id": "PDAPP-20261229-AAAAAAAA",
            "requester_user_id": MM,
            "status": "draft",
        }).encode("utf-8")
        + b"\n"
        + json.dumps({
            "event": "readiness_validated",
            "ticket_id": "PDAPP-20261229-AAAAAAAA",
            "status": "pending",
        }).encode("utf-8")
        + b"\n"
        + json.dumps({
            "event": "draft_created",
            "ticket": {
                "ticket_id": "PDAPP-20261229-BBBBBBBB",
                "requester_user_id": OTHER,
            },
            "status": "pending",
        }).encode("utf-8")
        + b"\n"
    )
    store = open_persistence(profile_scope(), eager=True)
    try:
        assert _ledger_path() == ledger
        assert ticket_belongs_to("PDAPP-20261229-AAAAAAAA", MM) is True
        assert ticket_belongs_to("PDAPP-20261229-BBBBBBBB", MM) is False
        _bind(store, profile, "parity-ledger")
        kept, refusal = bind_mcp_identity(
            "mcp__pdone_safe_ops__pd_one_approval_ticket_status",
            {"ticket_id": "PDAPP-20261229-AAAAAAAA"},
            {"parameters": {"properties": {"ticket_id": {}}}})
        assert refusal is None
        assert kept["ticket_id"] == "PDAPP-20261229-AAAAAAAA"
    finally:
        reset_portal_turn_scope()
        store.close()
        reset_hermes_home_override(home_token)


def test_unfiltered_ticket_list_and_shared_writes_are_refused(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools.pd_one_safe_ops_class import safe_ops_class

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-open-recheck")
        for name in (
            "pd_one_admin_approval_list_open",
            "pd_one_item_number_historical_sample_summary",
            "pd_one_dangerous_command_audit",
            "pd_one_appsheet_hr_employee_patch",
            "pd_one_appsheet_user_access",
            "pd_one_user_process_snapshot",
            "pd_one_auth_browser_status",
        ):
            assert safe_ops_class(name) == "refused"
            refusal = portal_tool_refusal(f"mcp__pdone_safe_ops__{name}")
            assert refusal and "not available" in refusal, name
        assert portal_tool_refusal("mcp__pdone_safe_ops__pd_one_approval_ticket_status") is None
        assert safe_ops_class("pd_one_appsheet_table_probe") == "open"
        assert portal_tool_refusal("mcp__pdone_safe_ops__pd_one_appsheet_table_probe") is None
    finally:
        reset_portal_turn_scope()
        store.close()


def test_portal_anchor_posts_neutral_text_only(tmp_path, monkeypatch):
    from gateway import portal_pdapp_bridge as bridge
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    home_token = set_hermes_home_override(tmp_path)
    posted = {}

    def _api(method, path, payload=None):
        if path == "/api/v4/users/me":
            return {"id": "b" * 26}
        if path == "/api/v4/channels/direct":
            return {"id": "d" * 26}
        if path == "/api/v4/posts":
            posted["message"] = payload["message"]
            return {"id": "e" * 26}
        return None

    monkeypatch.setattr(bridge, "_api", _api)
    try:
        result = bridge.ensure_portal_anchor(
            MM, "portal-session", "SECRET_HR_MARKER salary discussion")
        assert result["ok"] is True
        assert posted["message"] == "PD One portal approval anchor\nsession: portal-session"
        assert "SECRET_HR_MARKER" not in posted["message"]
        assert "salary" not in posted["message"]
    finally:
        reset_hermes_home_override(home_token)


def test_anchor_state_keeps_both_sessions_under_the_lock(tmp_path, monkeypatch):
    from gateway import portal_pdapp_bridge as bridge
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    home_token = set_hermes_home_override(tmp_path)
    posts = {"n": 0}

    def _api(method, path, payload=None):
        if path == "/api/v4/users/me":
            return {"id": "b" * 26}
        if path == "/api/v4/channels/direct":
            return {"id": "d" * 26}
        if path == "/api/v4/posts":
            posts["n"] += 1
            return {"id": f"{posts['n']:026d}"}
        return None

    monkeypatch.setattr(bridge, "_api", _api)
    monkeypatch.setattr(bridge, "_ANCHOR_MIN_INTERVAL_S", 0)
    try:
        first = bridge.ensure_portal_anchor(MM, "session-a")
        second = bridge.ensure_portal_anchor(OTHER, "session-b")
        assert first["ok"] and second["ok"]
        state = json.loads((tmp_path / "portal-pdapp-anchors.json").read_text(encoding="utf-8"))
        assert f"{MM}:session-a" in state
        assert f"{OTHER}:session-b" in state
    finally:
        reset_hermes_home_override(home_token)


def test_mattermost_token_follows_the_bound_profile_scope(monkeypatch):
    from agent.secret_scope import reset_secret_scope, set_secret_scope
    from gateway.portal_pdapp_bridge import _mattermost_auth

    token_a = set_secret_scope({
        "MATTERMOST_URL": "https://mm-a.example", "MATTERMOST_TOKEN": "token-a",
    })
    try:
        assert _mattermost_auth() == ("https://mm-a.example", "token-a")
    finally:
        reset_secret_scope(token_a)
    token_b = set_secret_scope({
        "MATTERMOST_URL": "https://mm-b.example", "MATTERMOST_TOKEN": "token-b",
    })
    try:
        assert _mattermost_auth() == ("https://mm-b.example", "token-b")
    finally:
        reset_secret_scope(token_b)


def test_dead_local_path_table_is_gone():
    import gateway.portal_dm_parity as parity
    assert not hasattr(parity, "local_path_mcp_tool")
    assert not hasattr(parity, "_LOCAL_PATH_MCP")
