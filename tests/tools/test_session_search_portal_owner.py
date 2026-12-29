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
    assert {"alice-portal", "alice-other", "bob-portal", "alice-mm"} <= search
    assert read_bob.get("success") is not False
