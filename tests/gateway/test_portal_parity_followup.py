"""Follow-up portal DM parity guards."""

from __future__ import annotations

import json
import os
from pathlib import Path

from gateway.portal_dm_parity import parity_turn_instruction
from gateway.portal_turn_scope import bind_portal_turn_scope, reset_portal_turn_scope
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from tools.portal_allowlist import portal_tool_refusal
from tools.portal_file_confine import confine_tool_call
from tools.portal_mcp_identity import bind_mcp_identity
from tools.registry import registry

EMP = "emp-alice"
MM = "mmAliceUserId0000000000001"
PERSON = "P-ALICE"
EMAIL = "alice@example.test"
SCHEMA = {"parameters": {"properties": {
    "request": {}, "dry_run": {}, "confirm_live_write": {},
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


def test_scratch_generator_output_lands_in_artifacts(tmp_path, monkeypatch):
    from gateway.platforms.api_server_artifacts import list_session_artifacts
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        scope = _bind(store, home, "parity-scratch-out")
        prompt = parity_turn_instruction(scope.artifact_root, scope.scratch_root)
        assert "artifact directory" in prompt
        assert "do not appear as artifacts" in prompt
        scratch_out = scope.scratch_root / "note.docx"
        args = {"output_path": str(scratch_out)}
        assert confine_tool_call(
            "mcp__pdone_safe_ops__pd_one_doc_build_artifact",
            args,
            {"parameters": {"properties": {"output_path": {}}}},
        ) is None
        landed = Path(args["output_path"])
        assert landed == scope.artifact_root.resolve() / "note.docx"
        landed.write_bytes(b"docx")
        listed = list_session_artifacts(EMP, "parity-scratch-out")
        assert any("note.docx" in json.dumps(item) for item in listed), listed
        receipt = {"receipt": str(scope.scratch_root / "sheet-receipt.json")}
        assert confine_tool_call(
            "mcp__pdone_safe_ops__pd_one_sheets_append",
            receipt,
            {"parameters": {"properties": {"receipt": {}}}},
        ) is None
        assert Path(receipt["receipt"]).parent == scope.scratch_root.resolve()
    finally:
        reset_portal_turn_scope()
        store.close()
