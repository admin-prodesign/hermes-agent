"""Review blockers for portal DM parity."""

from __future__ import annotations

import inspect
import json
import os
import threading
from pathlib import Path

from gateway.portal_turn_scope import bind_portal_turn_scope, reset_portal_turn_scope, stamp_portal_agent
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from tools.calls import handle_function_call
from tools.pd_one_ops._catalog import MCP_TOOLS
from tools.pd_one_safe_ops_class import IDENTITY_PARAMS, classified_catalog_names, safe_ops_class
from tools.portal_mcp_identity import bind_mcp_identity
from tools.registry import registry

EMP = "emp-alice"
MM = "mmAliceUserId000000000001"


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


def test_catalog_tools_are_classified():
    missing = sorted((set(MCP_TOOLS) | {"pd_one_appsheet_row_get"}) - classified_catalog_names())
    assert missing == []
    assert safe_ops_class("pd_one_not_a_real_tool") == "unclassified"


def test_declared_identity_parameters_are_covered(monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    import tools.pd_one_ops.pd_one_safe_ops_mcp as mcp

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    declared = {}
    for name in list(MCP_TOOLS) + ["pd_one_appsheet_row_get"]:
        fn = getattr(mcp, name, None)
        if fn is None:
            continue
        params = set(inspect.signature(fn).parameters)
        hit = sorted(params & IDENTITY_PARAMS)
        if hit:
            declared[name] = hit
    assert declared
    uncovered = []
    try:
        _bind(store, home, "parity-identity-cover")
        for name, keys in declared.items():
            schema = {"parameters": {"properties": {key: {} for key in keys}}}
            rewritten, refusal = bind_mcp_identity(
                f"mcp__pdone_safe_ops__{name}", {key: "someone-else" for key in keys}, schema)
            if refusal or any(rewritten.get(key) != MM for key in keys):
                uncovered.append(name)
    finally:
        reset_portal_turn_scope()
        store.close()
    assert uncovered == []


def test_identity_dispatch_uses_the_real_schema(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    import tools.pd_one_ops.pd_one_safe_ops_mcp as mcp

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    monkeypatch.setattr(
        "gateway.portal_pdapp_bridge.ensure_portal_anchor",
        lambda user_id, session_id, summary: {
            "ok": True, "channel_id": "c" * 26, "post_id": "p" * 26})
    seen = {}

    def _handler(args, **kwargs):
        seen.update(args)
        return json.dumps({"ok": True})

    name = "mcp__pdone_safe_ops__pd_one_sheets_get_range"
    signature = inspect.signature(mcp.pd_one_sheets_get_range)
    schema = {"name": name, "parameters": {"type": "object", "properties": {
        key: {"type": "string"} for key in signature.parameters}}}
    registry.register(name=name, toolset="parity-test", schema=schema, handler=_handler, override=True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-identity")
        result = registry.dispatch(name, {
            "spreadsheet_id": "sheet", "range": "A1",
            "requester_user_id": "someone-else", "sender_id": "someone-else",
        })
        assert "ok" in str(result)
        if "requester_user_id" in signature.parameters:
            assert seen.get("requester_user_id") == MM
        if "sender_id" in signature.parameters:
            assert seen.get("sender_id") == MM
        assert "sender_id" not in seen or "sender_id" in signature.parameters
    finally:
        reset_portal_turn_scope()
        store.close()


def test_ticket_requires_ledger_owner_and_target_channel_stays(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    ledger = home / "legacy-openclaw" / "workspace" / "state" / "admin-approval-tickets.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({
        "ticket_id": "PDAPP-20261229-AAAAAAAA", "requester_user_id": MM,
    }) + "\n", encoding="utf-8")
    monkeypatch.setattr("gateway.portal_pdapp_bridge._ledger_path", lambda: ledger)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-ticket")
        schema = {"parameters": {"properties": {"ticket_id": {}, "channel_id": {}}}}
        kept, refusal = bind_mcp_identity(
            "mcp__pdone_safe_ops__pd_one_mattermost_channel_member_add",
            {"ticket_id": "PDAPP-20261229-AAAAAAAA", "channel_id": "target-channel"},
            schema)
        assert refusal is None
        assert kept["ticket_id"] == "PDAPP-20261229-AAAAAAAA"
        assert kept["channel_id"] == "target-channel"
        _denied, refusal = bind_mcp_identity(
            "mcp__pdone_safe_ops__pd_one_approval_ticket_status",
            {"ticket_id": "PDAPP-20261229-BBBBBBBB"},
            {"parameters": {"properties": {"ticket_id": {}}}})
        assert refusal and "ticket" in refusal
        _claimed, refusal = bind_mcp_identity(
            "mcp__pdone_safe_ops__pd_one_appsheet_user_access",
            {"authorizing_post_id": "p" * 26},
            {"parameters": {"properties": {"authorizing_post_id": {}}}})
        assert refusal and "authorization" in refusal
    finally:
        reset_portal_turn_scope()
        store.close()


def test_unknown_mcp_and_worker_scheduling_are_refused(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools.portal_allowlist import portal_tool_refusal

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-unknown")
        assert portal_tool_refusal("mcp__pdone_worker_scheduling__solve") is not None
        assert portal_tool_refusal("mcp__unknown_server__tool") is not None
        assert portal_tool_refusal("mcp__pdone_safe_ops__pd_one_sheets_get_range") is None
        assert portal_tool_refusal("worker_scheduling_execute") is not None
    finally:
        reset_portal_turn_scope()
        store.close()


def test_relative_and_list_paths_are_rewritten(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools.portal_file_confine import confine_tool_call

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        scope = _bind(store, home, "parity-paths")
        inside = scope.artifact_root / "sheet.json"
        inside.write_text("{}", encoding="utf-8")
        args = {"input_paths": ["sheet.json", str(home / "outside.json")]}
        refusal = confine_tool_call("mcp__pdone_safe_ops__pd_one_json_artifact_inspect", args)
        assert refusal and "not available" in refusal
        args = {"path": "note.txt"}
        (scope.artifact_root / "note.txt").write_text("ok", encoding="utf-8")
        assert confine_tool_call("read_file", args) is None
        assert Path(args["path"]).is_absolute()
        assert str(scope.artifact_root.resolve()) in args["path"]
        artifact = {"path": "note.txt"}
        assert confine_tool_call("portal_artifact_read", artifact) is None
        assert artifact["path"] == "note.txt"
        skill = {"file_path": "references/guide.md"}
        assert confine_tool_call("skill_view", skill) is None
        assert skill["file_path"] == "references/guide.md"
        unknown = {"path": str(home / "outside.json")}
        refusal = confine_tool_call(
            "brand_new_file_tool", unknown,
            {"parameters": {"properties": {"path": {"type": "string"}}}})
        assert refusal and "not available" in refusal
    finally:
        reset_portal_turn_scope()
        store.close()


def test_spawned_child_without_copied_context_is_confined(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from run_agent import AIAgent

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    outside = home / "child-secret.txt"
    outside.write_text("child-secret", encoding="utf-8")
    try:
        _bind(store, home, "parity-spawn")
        child = AIAgent(
            api_key="fixture-only", base_url="http://127.0.0.1:9/v1",
            model="test/model", quiet_mode=True, platform="subagent")
        stamp_portal_agent(child)
        reset_portal_turn_scope()
        seen = {}

        def _run():
            seen["result"] = handle_function_call(
                "read_file", {"path": str(outside)}, agent=child)

        thread = threading.Thread(target=_run)
        thread.start()
        thread.join(10)
        assert "not available on this portal turn" in str(seen.get("result"))
        assert "child-secret" not in str(seen.get("result"))
    finally:
        reset_portal_turn_scope()
        store.close()


def test_recall_reads_the_stored_mattermost_dm_row(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools.session_search_portal import bind_portal_recall, portal_recall_blocks, reset_portal_recall

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    token = None
    try:
        _bind(store, home, "parity-recall-row")
        store.sessions.create(NewSession(
            session_id=SessionId("mm-own-row"), source="mattermost", user_id=MM,
            chat_type="dm", chat_id="channel-dm"))
        row = store.sessions.get("mm-own-row")
        assert row is not None
        assert row.source == "mattermost" and row.chat_type == "dm" and row.user_id == MM
        token = bind_portal_recall(EMP)
        assert portal_recall_blocks(store, "mm-own-row") is False
    finally:
        if token is not None:
            reset_portal_recall(token)
        reset_portal_turn_scope()
        store.close()


def test_non_admin_doc_build_lands_in_artifacts(tmp_path, monkeypatch):
    from gateway.platforms.api_server_artifacts import list_session_artifacts
    from persistence_assembly import open_persistence, profile_scope
    from tools.pd_one_ops.pd_one_safe_ops_mcp_part1 import pd_one_doc_build_artifact

    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    profile = tmp_path / "profiles" / "pdone"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(profile))
    home_token = set_hermes_home_override(profile)
    _policy(profile)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        scope = _bind(store, profile, "parity-doc")
        spec = scope.scratch_root / "spec.json"
        spec.write_text(json.dumps({
            "title": "Portal note",
            "sections": [{"type": "paragraph", "text": "hello"}],
        }), encoding="utf-8")
        output = scope.artifact_root / "note.docx"
        name = "mcp__pdone_safe_ops__pd_one_doc_build_artifact"
        registry.register(
            name=name, toolset="parity-test",
            schema={"name": name, "parameters": {"type": "object", "properties": {
                "spec_path": {"type": "string"}, "output_path": {"type": "string"}}}},
            handler=lambda args, **kwargs: pd_one_doc_build_artifact(
                args["spec_path"], args["output_path"]),
            override=True)
        result = registry.dispatch(name, {"spec_path": str(spec), "output_path": str(output)})
        assert output.is_file(), result
        listed = list_session_artifacts(EMP, "parity-doc")
        assert any("note.docx" in json.dumps(item) for item in listed), listed
    finally:
        reset_portal_turn_scope()
        store.close()
        reset_hermes_home_override(home_token)
