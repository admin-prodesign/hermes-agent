"""Non-admin parity reads of spill, delegation files, skills, and the AppSheet probe."""

from __future__ import annotations

import json
import os
from pathlib import Path

from gateway.pd_one_dm_identity import current_dm_authority
from gateway.portal_turn_scope import bind_portal_turn_scope, reset_portal_turn_scope
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from tools.calls import handle_function_call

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


def test_non_admin_reads_own_spill_skill_support_and_delegation_files(tmp_path, monkeypatch):
    from agent.subagents.live_log import create_live_transcripts
    from agent.subagents.results import _spill_summary_to_file
    from persistence_assembly import open_persistence, profile_scope
    from tools.results import maybe_persist_tool_result

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        scope = _bind(store, home, "parity-reads")
        spilled = maybe_persist_tool_result("spill-body-" + ("x" * 200), "web_extract", "call-spill", threshold=10)
        spill_path = next(scope.scratch_root.joinpath("spillover").glob("*.txt"))
        assert str(spill_path) in spilled
        read_spill = handle_function_call("read_file", {"path": str(spill_path)})
        assert "spill-body-" in str(read_spill)

        skill_dir = home / "skills" / "demo"
        support = skill_dir / "references" / "note.md"
        support.parent.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: demo\ndescription: demo skill\n---\nskill-body\n", encoding="utf-8")
        support.write_text("support-body", encoding="utf-8")
        assert "support-body" in str(handle_function_call("read_file", {"path": str(support)}))
        viewed = handle_function_call("skill_view", {"name": "demo", "file_path": "references/note.md"})
        assert "support-body" in str(viewed)

        _deleg, _writers, paths = create_live_transcripts([{"goal": "write parser"}])
        assert paths and Path(paths[0]).is_relative_to(scope.scratch_root)
        Path(paths[0]).write_text("child-transcript", encoding="utf-8")
        assert "child-transcript" in str(handle_function_call("read_file", {"path": paths[0]}))
        summary = _spill_summary_to_file(0, "summary-body")
        assert summary and Path(summary).is_relative_to(scope.scratch_root)
        assert "summary-body" in str(handle_function_call("read_file", {"path": summary}))

        foreign = home / "cache" / "delegation" / "live" / "deleg_other" / "task-0.log"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("other-session", encoding="utf-8")
        denied = handle_function_call("read_file", {"path": str(foreign)})
        assert "not available on this portal turn" in str(denied)
        assert "other-session" not in str(denied)
    finally:
        reset_portal_turn_scope()
        store.close()


def test_non_admin_appsheet_probe_sees_bound_identity_and_redacts(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools import pd_one_safe_ops as ops
    from tools.pd_one_safe_ops_mcp import call_mcp_tool

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    row = {"Name": "Ada", "Salary": "120000", "職等代碼": "G7"}
    monkeypatch.setattr(ops, "fetch_appsheet_rows", lambda table, query="": [dict(row)])
    store = open_persistence(profile_scope(), eager=True)
    before = {path for path in home.rglob("*") if path.is_file()}
    try:
        scope = _bind(store, home, "parity-probe")
        seen = {}

        def _capture(table, query=""):
            authority = current_dm_authority()
            seen["user_id"] = None if authority is None else authority.user_id
            seen["parity"] = None if authority is None else authority.parity
            return [dict(row)]

        monkeypatch.setattr(ops, "fetch_appsheet_rows", _capture)
        payload = json.loads(handle_function_call("pd_one_appsheet_table_probe", {"table": "HRS_Data"}))
        assert seen == {"user_id": MM, "parity": True}
        text = json.dumps(payload)
        assert "Ada" in text and "120000" not in text and "G7" not in text
        mcp_payload = call_mcp_tool("pd_one_appsheet_table_probe", {"table": "HRS_Data", "query": "Ada"})
        mcp_text = json.dumps(mcp_payload)
        assert "120000" not in mcp_text and "G7" not in mcp_text
        after = {path for path in home.rglob("*") if path.is_file()}
        assert after == before
        assert scope.artifact_root.exists()
    finally:
        reset_portal_turn_scope()
        store.close()


def test_lower_priority_local_tools_stay_within_their_own_roots(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools.pd_one_ops.pd_one_safe_ops_part1 import _approved_local_file_search_path
    from tools.pd_one_safe_ops_class import safe_ops_class
    from tools.portal_allowlist import portal_tool_refusal
    from tools.portal_file_confine import confine_tool_call

    home = Path(os.environ["HERMES_HOME"])
    _policy(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        scope = _bind(store, home, "parity-local")
        target = scope.artifact_root / "note.txt"
        target.write_text("session-note", encoding="utf-8")
        assert safe_ops_class("pd_one_local_file_search") == "confined"
        confined = confine_tool_call(
            "mcp__pdone_safe_ops__pd_one_local_file_search",
            {"paths": [str(target)]},
            {"parameters": {"properties": {"paths": {}}}},
        )
        assert confined is None
        try:
            _approved_local_file_search_path(str(target))
            accepted = True
        except SystemExit:
            accepted = False
        # The tool's own approved roots are the profile tree, not the session artifact root.
        assert accepted is False
        pattern = confine_tool_call(
            "mcp__pdone_safe_ops__pd_one_local_file_search",
            {"patterns": ["*.txt"]},
            {"parameters": {"properties": {"patterns": {}, "paths": {}}}},
        )
        assert pattern and "not available" in pattern
        assert safe_ops_class("pd_one_local_artifact_copy") == "refused"
        assert safe_ops_class("pd_one_equipment_workbook_build") == "refused"
        assert portal_tool_refusal("browser_exec")
        assert portal_tool_refusal("web_search") is None
        assert portal_tool_refusal("web_extract") is None
    finally:
        reset_portal_turn_scope()
        store.close()
