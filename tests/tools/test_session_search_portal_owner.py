"""Portal-owned recall: a scoped turn reads only sessions with that employee's marker.

The current session's ``_pd_portal_owner`` marker decides the limit, so it holds
when ``group_sessions.recall_scope`` is ``shared`` and on a delegated child whose
own row has no marker. An unmarked current session keeps profile-wide recall.
"""

from __future__ import annotations

import json
import os

import pytest

from hermes_constants import get_hermes_home
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_seed import seed_messages, seed_session

PORTAL_OWNER_KEY = "_pd_portal_owner"
EMP_A = "mmAliceUserId000000000001"
EMP_B = "mmBobUserId00000000000002"


@pytest.fixture(autouse=True)
def _no_ambient_turn(monkeypatch):
    for name in [n for n in os.environ if n.startswith("HERMES_SESSION_")]:
        monkeypatch.delenv(name)


def _marker(employee_id: str, session_id: str) -> dict:
    return {PORTAL_OWNER_KEY: {"employee_id": employee_id, "artifact_session_id": session_id}}


@pytest.fixture
def db(tmp_path):
    with open_persistence(profile_scope(home=tmp_path), eager=True) as handle:
        seed_session(
            handle, "alice-portal", "api_server", user_id=EMP_A,
            model_config=_marker(EMP_A, "alice-portal"), title="Alice portal")
        seed_messages(
            handle, "alice-portal",
            {"role": "user", "content": "alice portal quartz budget"},
            {"role": "assistant", "content": "noted alice quartz"})
        seed_session(
            handle, "alice-other", "api_server", user_id=EMP_A,
            model_config=_marker(EMP_A, "alice-other"), title="Alice other")
        seed_messages(
            handle, "alice-other",
            {"role": "user", "content": "alice other quartz ledger"},
            {"role": "assistant", "content": "noted alice ledger"})
        seed_session(
            handle, "bob-portal", "api_server", user_id=EMP_B,
            model_config=_marker(EMP_B, "bob-portal"), title="Bob portal")
        bob_ids = seed_messages(
            handle, "bob-portal",
            {"role": "user", "content": "bob portal quartz secret"},
            {"role": "assistant", "content": "noted bob quartz"})
        seed_session(handle, "alice-mm", "mattermost", user_id=EMP_A, title="Alice mattermost")
        seed_messages(
            handle, "alice-mm",
            {"role": "user", "content": "alice mattermost quartz note"},
            {"role": "assistant", "content": "noted mattermost quartz"})
        handle.sessions.create(NewSession(
            session_id=SessionId("alice-child"), source="subagent",
            parent_session_id=SessionId("alice-portal"),
            model_config={"_delegate_from": "alice-portal"}))
        seed_session(handle, "plain-now", "cli")
        handle.bob_anchor = bob_ids[0]
        yield handle


def _payload(raw: str) -> dict:
    return json.loads(raw)


def _ids(raw: str) -> set[str]:
    return {row["session_id"] for row in _payload(raw).get("results", [])}


def _search(db, **kwargs):
    from tools.session_search_tool import session_search
    return session_search(db=db, persistence=db, **kwargs)


@pytest.mark.parametrize("config", ["", "group_sessions:\n  recall_scope: sender\n"])
def test_portal_turn_recall_stays_on_the_owner_marker(db, config):
    (get_hermes_home() / "config.yaml").write_text(config, encoding="utf-8")
    current = "alice-portal"
    search = _ids(_search(db, query="quartz", limit=10, current_session_id=current))
    browse = _ids(_search(db, limit=10, current_session_id=current))
    read_bob = _payload(_search(db, session_id="bob-portal", current_session_id=current))
    read_mm = _payload(_search(db, session_id="alice-mm", current_session_id=current))
    read_own = _payload(_search(db, session_id="alice-other", current_session_id=current))
    in_bob = _payload(_search(
        db, session_id="bob-portal", query="quartz", current_session_id=current))
    scroll_bob = _payload(_search(
        db, session_id="bob-portal", around_message_id=db.bob_anchor, current_session_id=current))

    assert "alice-other" in search
    assert "bob-portal" not in search
    assert "alice-mm" not in search
    assert "bob-portal" not in browse
    assert "alice-mm" not in browse
    assert "alice-other" in browse
    assert read_bob.get("success") is False
    assert read_mm.get("success") is False
    assert read_own.get("success") is not False
    assert in_bob.get("success") is False
    assert scroll_bob.get("success") is False


def test_delegated_child_inherits_the_parent_portal_marker(db):
    read_bob = _payload(_search(db, session_id="bob-portal", current_session_id="alice-child"))
    read_own = _payload(_search(db, session_id="alice-other", current_session_id="alice-child"))
    browse = _ids(_search(db, limit=10, current_session_id="alice-child"))
    assert read_bob.get("success") is False
    assert read_own.get("success") is not False
    assert "bob-portal" not in browse
    assert "alice-mm" not in browse


def test_unmarked_session_keeps_profile_wide_recall(db):
    search = _ids(_search(db, query="quartz", limit=10, current_session_id="plain-now"))
    read_bob = _payload(_search(db, session_id="bob-portal", current_session_id="plain-now"))
    read_child = _payload(_search(db, session_id="alice-child", current_session_id="plain-now"))
    read_mm = _payload(_search(db, session_id="alice-mm", current_session_id="plain-now"))
    browse = _ids(_search(db, limit=10, current_session_id="plain-now"))
    assert "alice-mm" in search
    assert "alice-portal" not in search
    assert "alice-other" not in search
    assert "bob-portal" not in search
    assert read_bob.get("success") is False
    assert read_child.get("success") is False
    assert read_mm.get("success") is not False
    assert "alice-mm" in browse
    assert "bob-portal" not in browse
    assert "alice-portal" not in browse


def test_unmarked_browse_pages_past_portal_sessions(db):
    for index in range(3):
        seed_session(db, f"plain-old-{index}", "cli", title=f"Plain old {index}")
        seed_messages(db, f"plain-old-{index}", {"role": "user", "content": f"plain old quartz {index}"})
    for index in range(20):
        seed_session(
            db, f"portal-recent-{index}", "api_server", user_id=EMP_A,
            model_config=_marker(EMP_A, f"portal-recent-{index}"), title=f"Portal recent {index}")
        seed_messages(
            db, f"portal-recent-{index}",
            {"role": "user", "content": f"portal recent quartz {index}"})
    browse = _ids(_search(db, limit=3, current_session_id="plain-now"))
    assert len(browse) == 3
    assert not any(session_id.startswith("portal-recent-") for session_id in browse)
    assert "bob-portal" not in browse
    assert "alice-portal" not in browse


def test_child_without_a_stored_row_keeps_the_carried_owner(db):
    from tools.session_search_portal import portal_owner_scope

    with portal_owner_scope(EMP_A):
        read_bob = _payload(_search(db, session_id="bob-portal", current_session_id="missing-child"))
        read_own = _payload(_search(db, session_id="alice-other", current_session_id="missing-child"))
        browse = _ids(_search(db, limit=10, current_session_id="missing-child"))
    assert read_bob.get("success") is False
    assert read_own.get("success") is not False
    assert "bob-portal" not in browse
    assert "alice-mm" not in browse


def test_remembered_child_session_keeps_the_parent_owner(db):
    from tools.session_search_portal import remember_session_owner

    remember_session_owner("remembered-child", EMP_A)
    read_bob = _payload(_search(db, session_id="bob-portal", current_session_id="remembered-child"))
    read_own = _payload(_search(db, session_id="alice-other", current_session_id="remembered-child"))
    assert read_bob.get("success") is False
    assert read_own.get("success") is not False


def test_cross_profile_read_hides_portal_sessions(tmp_path, monkeypatch):
    from pathlib import Path

    from gateway.session_policy import _ACTIVE_POLICY
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    from tools.session_search_tool import session_search

    root = tmp_path / ".hermes"
    pdone = root / "profiles" / "pdone"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(root))
    root.mkdir(parents=True)
    pdone.mkdir(parents=True)
    (root / "config.yaml").write_text("{}\n", encoding="utf-8")
    (pdone / "config.yaml").write_text("{}\n", encoding="utf-8")
    with open_persistence(profile_scope(home=root)) as owner:
        seed_session(owner, "owner-now", "cli")
    with open_persistence(profile_scope(home=pdone)) as remote:
        seed_session(
            remote, "pdone-portal", "api_server", user_id=EMP_A,
            model_config=_marker(EMP_A, "pdone-portal"), title="Pdone portal")
        seed_messages(remote, "pdone-portal", {"role": "user", "content": "pdone portal quartz secret"})
        seed_session(remote, "pdone-plain", "mattermost", user_id=EMP_A, title="Pdone plain")
        seed_messages(remote, "pdone-plain", {"role": "user", "content": "pdone plain quartz note"})
    from agent import secret_scope
    monkeypatch.setattr(secret_scope, "_MULTIPLEX_ACTIVE", True)
    token = set_hermes_home_override(root)
    policy = _ACTIVE_POLICY.set(None)
    try:
        search = json.loads(session_search(
            query="quartz", limit=10, profile="pdone", current_session_id="owner-now"))
        read_portal = json.loads(session_search(
            session_id="pdone-portal", profile="pdone", current_session_id="owner-now"))
        read_plain = json.loads(session_search(
            session_id="pdone-plain", profile="pdone", current_session_id="owner-now"))
    finally:
        _ACTIVE_POLICY.reset(policy)
        reset_hermes_home_override(token)
    found = {row["session_id"] for row in search.get("results", [])}
    assert "pdone-plain" in found
    assert "pdone-portal" not in found
    assert read_portal.get("success") is False
    assert read_plain.get("success") is not False


def test_scoped_missing_row_refuses_recall(db, monkeypatch):
    (get_hermes_home() / "config.yaml").write_text(
        "platforms:\n  api_server:\n    require_caller_identity: true\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", "api_server")
    refused = _payload(_search(db, query="quartz", limit=10, current_session_id="missing-child"))
    assert refused.get("success") is False


@pytest.mark.parametrize("platform, current", [
    ("mattermost", None),
    ("mattermost", "missing-mm"),
    ("cron", None),
    ("cron", "missing-cron"),
])
def test_scoped_unmarked_search_without_a_row_hides_portal_sessions(db, monkeypatch, platform, current):
    (get_hermes_home() / "config.yaml").write_text(
        "platforms:\n  api_server:\n    require_caller_identity: true\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", platform)
    search = _payload(_search(db, query="quartz", limit=10, current_session_id=current))
    browse = _payload(_search(db, limit=10, current_session_id=current))
    found = {row["session_id"] for row in search.get("results", [])}
    browsed = {row["session_id"] for row in browse.get("results", [])}
    assert search.get("success") is not False
    assert browse.get("success") is not False
    assert "alice-mm" in found
    assert "alice-portal" not in found
    assert "bob-portal" not in found
    assert "alice-portal" not in browsed
    assert "bob-portal" not in browsed
