"""Follow-up portal DM parity guards."""

from __future__ import annotations

import json
import os
from pathlib import Path

from gateway.portal_dm_parity import parity_turn_instruction
from gateway.portal_turn_scope import bind_portal_turn_scope, reset_portal_turn_scope
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from tools.calls import handle_function_call
from tools.portal_allowlist import portal_tool_refusal
from tools.portal_file_confine import confine_tool_call
from tools.portal_mcp_identity import bind_mcp_identity
from tools.registry import registry

EMP = "emp-alice"
MM = "mmAliceUserId0000000000001"
PERSON = "P-ALICE"
EMAIL = "alice@example.test"
SCHEMA = {"parameters": {"properties": {
    "request": {}, "dry_run": {}, "confirm_live_write": {}, "action": {}, "payload": {},
    "requester_person_id": {}, "requester_email": {},
}}}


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


def _policy(home: Path, *, mapped: bool = True, admin: bool = False) -> None:
    cache = home / "policy-cache" / "mattermost" / "users"
    cache.mkdir(parents=True, exist_ok=True)
    record = {
        "found": True, "active": True, "decision": "allow_dm",
        "mattermostUserId": MM, "roles": ["admin"] if admin else ["employee"],
    }
    if mapped:
        record["mattermostEmail"] = EMAIL
        record["identity"] = {"appsheetPersonId": PERSON}
    (cache / f"{MM}.json").write_text(json.dumps(record), encoding="utf-8")
    (home / "config.yaml").write_text(json.dumps(_config(home)), encoding="utf-8")


def _bind(store, home: Path, session_id: str):
    store.sessions.create(NewSession(
        session_id=SessionId(session_id), source="api_server",
        model_config={"_pd_portal_owner": {
            "employee_id": EMP, "artifact_session_id": session_id,
            "mattermost_user_id": MM}}))
    return bind_portal_turn_scope(store, session_id, _config(home), platform="api_server")


def test_appsheet_record_ops_binds_policy_requester(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools.pd_one_safe_ops_class import safe_ops_class

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    seen = {}
    name = "mcp__pdone_safe_ops__appsheet_record_ops"
    try:
        _bind(store, home, "parity-appsheet")
        assert safe_ops_class("appsheet_record_ops") == "open"
        assert portal_tool_refusal(name) is None
        registry.register(
            name=name, toolset="parity-test",
            schema={"name": name, **SCHEMA},
            handler=lambda args, **kwargs: seen.update(args) or json.dumps({"ok": True}),
            override=True)
        result = registry.dispatch(name, {
            "request": "list open cases",
            "dry_run": True,
            "confirm_live_write": "",
            "requester_person_id": "P-OTHER",
            "requester_email": "other@example.test",
        })
        assert "ok" in str(result), result
        assert seen["requester_person_id"] == PERSON
        assert seen["requester_email"] == EMAIL
        assert seen["dry_run"] is True
        assert seen["confirm_live_write"] == ""
        rewritten, refusal = bind_mcp_identity(name, {
            "requester_person_id": "P-OTHER", "requester_email": "other@example.test",
        }, SCHEMA)
        assert refusal is None
        assert rewritten["requester_person_id"] == PERSON
        assert rewritten["requester_email"] == EMAIL
    finally:
        reset_portal_turn_scope()
        store.close()


def test_appsheet_record_ops_refuses_missing_mapping(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    _policy(home, mapped=False)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-appsheet-missing")
        _rewritten, refusal = bind_mcp_identity(
            "mcp__pdone_safe_ops__appsheet_record_ops",
            {"requester_person_id": "P-OTHER", "requester_email": "other@example.test"},
            SCHEMA)
        assert refusal and "mapping" in refusal
        _missing, schema_refusal = bind_mcp_identity(
            "mcp__pdone_safe_ops__appsheet_record_ops",
            {"request": "list open cases"},
            {"parameters": {"properties": {"request": {}}}})
        assert schema_refusal and "mapping" in schema_refusal
    finally:
        reset_portal_turn_scope()
        store.close()


def test_kanban_tools_are_refused_on_parity_turns(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        for admin in (False, True):
            _policy(home, admin=admin)
            reset_portal_turn_scope()
            _bind(store, home, f"parity-kanban-{int(admin)}")
            for name in ("kanban_create", "kanban_list", "kanban_complete", "kanban_attach"):
                refusal = portal_tool_refusal(name)
                assert refusal and "kanban" in refusal, (admin, name, refusal)
            cron = portal_tool_refusal("cronjob_manage")
            assert cron and "cron" in cron
    finally:
        reset_portal_turn_scope()
        store.close()


def test_scratch_write_then_read_keeps_the_same_path(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        scope = _bind(store, home, "parity-scratch-rw")
        prompt = parity_turn_instruction(scope.artifact_root, scope.scratch_root)
        assert "artifact directory" in prompt
        assert "do not appear as artifacts" in prompt
        scratch_path = scope.scratch_root / "notes" / "draft.txt"
        written = handle_function_call("write_file", {
            "path": str(scratch_path), "content": "scratch-body"})
        assert scratch_path.is_file(), written
        assert scratch_path.read_text(encoding="utf-8") == "scratch-body"
        assert not (scope.artifact_root / "draft.txt").exists()
        read_back = handle_function_call("read_file", {"path": str(scratch_path)})
        assert "scratch-body" in str(read_back), read_back
        generator = {"output_path": str(scope.scratch_root / "note.docx")}
        assert confine_tool_call(
            "mcp__pdone_safe_ops__pd_one_doc_build_artifact",
            generator,
            {"parameters": {"properties": {"output_path": {}}}},
        ) is None
        assert Path(generator["output_path"]) == (scope.scratch_root / "note.docx").resolve()
    finally:
        reset_portal_turn_scope()
        store.close()


def test_non_admin_appsheet_refuses_unbound_actions_and_created_by(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    name = "mcp__pdone_safe_ops__appsheet_record_ops"
    try:
        _bind(store, home, "parity-appsheet-actions")
        allowed, refusal = bind_mcp_identity(name, {
            "action": "nl_request",
            "request": "create a case title: Pump; created by: P-ALICE",
        }, SCHEMA)
        assert refusal is None, refusal
        assert allowed["requester_person_id"] == PERSON
        _bulk, bulk_refusal = bind_mcp_identity(name, {
            "action": "bulk_create_cases",
            "payload": {"cases": [{"title": "Pump", "created_by": "P-OTHER"}]},
        }, SCHEMA)
        assert bulk_refusal and "not available" in bulk_refusal
        _other, other_refusal = bind_mcp_identity(name, {
            "action": "export_cases", "request": "list open cases",
        }, SCHEMA)
        assert other_refusal and "not available" in other_refusal
        _spoof, spoof_refusal = bind_mcp_identity(name, {
            "action": "nl_request",
            "request": "create a case title: Pump; created by: P-OTHER",
        }, SCHEMA)
        assert spoof_refusal and "Created By" in spoof_refusal
        _fields, fields_refusal = bind_mcp_identity(name, {
            "action": "nl_request",
            "request": "list open cases",
            "payload": {"fields": {"Created By": "P-OTHER"}},
        }, SCHEMA)
        assert fields_refusal and "Created By" in fields_refusal
    finally:
        reset_portal_turn_scope()
        store.close()


def test_admin_appsheet_bulk_create_stays_available(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    _policy(home, admin=True)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-appsheet-admin")
        rewritten, refusal = bind_mcp_identity(
            "mcp__pdone_safe_ops__appsheet_record_ops",
            {"action": "bulk_create_cases", "payload": {"cases": [{"title": "Pump"}]}},
            SCHEMA)
        assert refusal is None, refusal
        assert rewritten["requester_person_id"] == PERSON
    finally:
        reset_portal_turn_scope()
        store.close()

