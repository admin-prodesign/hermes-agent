"""Parity stream replies and private HR lookup follow the employee's DM role."""

from __future__ import annotations

import json
import os
from pathlib import Path

from gateway.portal_dm_parity import portal_stream_delta
from gateway.portal_stream_controls import portal_stream_completed, stamp_portal_hr_rule
from gateway.portal_turn_scope import (
    bind_portal_turn_scope, note_portal_dispatch_agent, reset_portal_turn_scope, stamp_portal_agent)
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from tools.calls import handle_function_call
from tools.pd_one_hr_fields import filter_private_hr_text

EMP = "emp-alice"
MM = "mmAliceUserId000000000001"
REPLY = "The salary 120000 figure stays in this reply."


def _config(home: Path) -> dict:
    return {
        "platforms": {"api_server": {
            "require_caller_identity": True,
            "pd_one_policy_bridge": True,
            "pd_one_hermes_policy_root": str(home),
            "pd_one_policy_cache_users": str(home / "policy-cache" / "mattermost" / "users"),
            "pd_one_portal_dm_parity": True,
        }},
        "mattermost": {
            "pd_one_policy_cache_users": str(home / "policy-cache" / "mattermost" / "users"),
            "pd_one_channel_scopes": {
                "_default": {"agent_id": "employee-dm", "name": "Employee DM"},
            },
        },
    }


def _policy(home: Path, *, admin: bool) -> None:
    cache = home / "policy-cache" / "mattermost" / "users"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{MM}.json").write_text(json.dumps({
        "found": True, "active": True, "decision": "allow_dm",
        "mattermostUserId": MM, "roles": ["admin"] if admin else ["employee"],
    }), encoding="utf-8")


def _bind(store, home: Path, session_id: str, *, admin: bool):
    _policy(home, admin=admin)
    store.sessions.create(NewSession(
        session_id=SessionId(session_id), source="api_server",
        model_config={"_pd_portal_owner": {
            "employee_id": EMP, "artifact_session_id": session_id,
            "mattermost_user_id": MM}}))
    return bind_portal_turn_scope(store, session_id, _config(home), platform="api_server")


def test_completed_reply_uses_the_same_dm_rule_as_deltas(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools import pd_one_safe_ops as ops

    home = Path(os.environ["HERMES_HOME"])
    cache = home / "policy-cache" / "mattermost" / "users"
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    monkeypatch.setattr(ops, "policy_cache_directory", lambda: str(cache))
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-hr-staff", admin=False)
        staff_delta = portal_stream_delta(REPLY)
        staff_live = filter_private_hr_text(REPLY, hr_only=False, chat_id=f"portal-dm:{MM}")
        staff_run = stamp_portal_hr_rule({"final_response": REPLY})
        reset_portal_turn_scope()
        staff_done = portal_stream_completed(REPLY, staff_run, "parity-hr-staff")
        assert "120000" not in staff_delta
        assert staff_done == staff_live
        assert "120000" not in staff_done
        assert "_portal_hr_rule" not in staff_run

        _bind(store, home, "parity-hr-admin", admin=True)
        admin_delta = portal_stream_delta(REPLY)
        admin_run = json.loads(json.dumps(stamp_portal_hr_rule({"final_response": REPLY})))
        reset_portal_turn_scope()
        admin_done = portal_stream_completed(REPLY, admin_run, "parity-hr-admin")
        assert admin_delta == REPLY
        assert admin_done == REPLY
    finally:
        reset_portal_turn_scope()
        store.close()


def test_private_hr_lookup_follows_the_portal_dm_role(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools import pd_one_safe_ops as ops

    home = Path(os.environ["HERMES_HOME"])
    cache = home / "policy-cache" / "mattermost" / "users"
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    monkeypatch.setattr(ops, "policy_cache_directory", lambda: str(cache))
    monkeypatch.setattr(ops, "fetch_appsheet_rows", lambda table, query="": [{
        "Name": "Ada", "Salary": "120000", "職等代碼": "G7"}])
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-lookup-staff", admin=False)
        refused = json.loads(handle_function_call(
            "pd_one_hr_private_lookup", {"table": "HRS_Data", "query": "Ada"}))
        assert "HR or admin" in str(refused.get("error") or "")
        assert "120000" not in json.dumps(refused)
        reset_portal_turn_scope()

        _bind(store, home, "parity-lookup-admin", admin=True)
        allowed = json.loads(handle_function_call(
            "pd_one_hr_private_lookup", {"table": "HRS_Data", "query": "Ada"}))
        assert allowed["rows"][0]["Salary"] == "120000"
    finally:
        reset_portal_turn_scope()
        store.close()


def _write_parity_config(home: Path) -> None:
    (home / "config.yaml").write_text(
        "platforms:\n  api_server:\n    pd_one_portal_dm_parity: true\n",
        encoding="utf-8")


def test_missing_hr_rule_redacts_a_parity_portal_reply(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    _write_parity_config(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-hr-missing", admin=True)
        reset_portal_turn_scope()
        missing = portal_stream_completed(REPLY, {"final_response": REPLY}, "parity-hr-missing")
        assert "120000" not in missing
        unmarked = portal_stream_completed(REPLY, {"final_response": REPLY}, "no-such-session")
        assert unmarked == REPLY
    finally:
        reset_portal_turn_scope()
        store.close()


def test_consecutive_runs_keep_their_own_hr_rule(tmp_path, monkeypatch):
    from persistence_assembly import open_persistence, profile_scope
    from tools import pd_one_safe_ops as ops

    home = Path(os.environ["HERMES_HOME"])
    cache = home / "policy-cache" / "mattermost" / "users"
    _write_parity_config(home)
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    monkeypatch.setattr(ops, "policy_cache_directory", lambda: str(cache))
    store = open_persistence(profile_scope(), eager=True)
    try:
        _bind(store, home, "parity-hr-first", admin=False)
        first = stamp_portal_hr_rule({"final_response": REPLY})
        reset_portal_turn_scope()

        _policy(home, admin=True)
        bind_portal_turn_scope(store, "parity-hr-first", _config(home), platform="api_server")
        second = stamp_portal_hr_rule({"final_response": REPLY})
        reset_portal_turn_scope()

        assert "120000" not in portal_stream_completed(REPLY, first, "parity-hr-first")
        assert portal_stream_completed(REPLY, second, "parity-hr-first") == REPLY
        leftover = portal_stream_completed(REPLY, {"final_response": REPLY}, "parity-hr-first")
        assert "120000" not in leftover
    finally:
        reset_portal_turn_scope()
        store.close()


def test_lost_portal_scope_does_not_write_shared_delegation_cache(tmp_path, monkeypatch):
    from agent.subagents.live_log import create_live_transcripts
    from agent.subagents.results import _spill_summary_to_file
    from persistence_assembly import open_persistence, profile_scope

    home = Path(os.environ["HERMES_HOME"])
    monkeypatch.setattr("gateway.portal_dm_parity.parity_gates_ready", lambda: True)
    store = open_persistence(profile_scope(), eager=True)
    shared = home / "cache" / "delegation"
    try:
        _bind(store, home, "parity-lost-scope", admin=False)
        agent = type("Agent", (), {})()
        stamp_portal_agent(agent)
        agent._portal_turn_scope = None
        reset_portal_turn_scope()
        note_portal_dispatch_agent(agent)
        before = {path for path in shared.rglob("*")} if shared.exists() else set()
        deleg_id, writers, paths = create_live_transcripts([{"goal": "write parser"}])
        spilled = _spill_summary_to_file(0, "lost-scope-summary")
        after = {path for path in shared.rglob("*")} if shared.exists() else set()
        assert deleg_id is None and paths == [] and writers == [None]
        assert spilled is None
        assert after == before
    finally:
        note_portal_dispatch_agent(None)
        reset_portal_turn_scope()
        store.close()
