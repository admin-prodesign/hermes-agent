"""Quiet-window gate: profile resolution, missing DBs, and idle goals.

Nothing here writes to the real Hermes home. Paths are temp placeholders.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sqlite3
import tempfile
import threading
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.deploy.nemo.cli import cmd_gate
from scripts.deploy.nemo.gate import (
    STALE_INFLIGHT_S, MissingProfileDatabase, inspect_db, poll_until_quiet, profile_db,
)
from scripts.deploy.nemo.layout import DEFAULT_PROFILES, DEFAULT_STALE_GOAL_S, profile_home

DAY = 24 * 3600.0
NOW = 1_800_000_000.0


def _write_db(path: Path, *, message_at: float | None = NOW - 120, goals=(), turn_leases=()) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE messages (timestamp REAL)")
    if message_at is not None:
        conn.execute("INSERT INTO messages (timestamp) VALUES (?)", (message_at,))
    conn.execute("CREATE TABLE session_turn_leases (conversation_id TEXT, expires_at REAL)")
    conn.execute("CREATE TABLE compression_locks (session_id TEXT, expires_at REAL)")
    for conversation_id, expires_at in turn_leases:
        conn.execute("INSERT INTO session_turn_leases VALUES (?, ?)", (conversation_id, expires_at))
    conn.execute("CREATE TABLE state_meta (key TEXT, value TEXT)")
    for key, value in goals:
        conn.execute("INSERT INTO state_meta (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()


def _goal(*, status="active", turns_used=0, created_at=NOW - 30 * DAY, last_turn_at=0.0) -> str:
    return json.dumps({
        "status": status,
        "turns_used": turns_used,
        "created_at": created_at,
        "last_turn_at": last_turn_at,
    })


def test_profile_home_default_and_empty_are_top_level(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    assert profile_home(home, "default") == home
    assert profile_home(home, "") == home
    assert profile_db(home, "default") == home / "state.db"


def test_profile_home_pdneo_alias_is_top_level(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    assert profile_home(home, "pdneo") == home
    assert profile_db(home, "pdneo") == home / "state.db"
    assert profile_db(home, "pdneo") != home / "profiles" / "pdneo" / "state.db"


def test_profile_home_named_profile_stays_under_profiles(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    assert profile_home(home, "pdone") == home / "profiles" / "pdone"
    assert profile_db(home, "pdone") == home / "profiles" / "pdone" / "state.db"


def test_default_profiles_resolve_pd_neo_to_the_top_level_home(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    assert DEFAULT_PROFILES[0] == "pdone"
    assert "default" in DEFAULT_PROFILES
    neo = DEFAULT_PROFILES[1]
    assert profile_home(home, neo) == home


def _socket_idle(_home: Path, _profile: str) -> bool:
    return False


def _frozen_clock() -> tuple:
    state = {"mono": 0.0}

    def clock() -> float:
        return state["mono"]

    def sleep(seconds: float) -> None:
        state["mono"] += seconds

    return clock, sleep


def test_gate_reads_top_level_db_for_default_and_pdneo_alias(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    _write_db(home / "state.db")
    _write_db(home / "profiles" / "pdone" / "state.db")
    for name in ("default", "pdneo"):
        clock, sleep = _frozen_clock()
        ok, snaps = poll_until_quiet(
            home, ("pdone", name), quiet_s=90, poll_s=1, timeout_s=1,
            now_fn=lambda: NOW, sleep_fn=sleep, clock_fn=clock, busy_fn=_socket_idle,
        )
        assert ok is True
        assert snaps[1].profile == name
        assert snaps[1].db == home / "state.db"
        assert snaps[1].missing is False


def test_missing_db_fails_fast_with_a_clear_message(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    home.mkdir()
    slept: list[float] = []
    with pytest.raises(MissingProfileDatabase) as raised:
        poll_until_quiet(
            home, ("pdone",), quiet_s=90, poll_s=30, timeout_s=600,
            now_fn=lambda: NOW, sleep_fn=slept.append, clock_fn=lambda: 10.0,
        )
    assert slept == []
    message = str(raised.value)
    db = home / "profiles" / "pdone" / "state.db"
    assert "does not exist" in message
    assert "pdone" in message
    assert str(db) in message


def test_cmd_gate_missing_db_is_a_loud_failure(tmp_path: Path, capsys) -> None:
    home = tmp_path / "hermes"
    home.mkdir()
    code = cmd_gate(Namespace(
        hermes_home=str(home), profiles=["pdone"], quiet=90.0, poll=1.0,
        timeout=600.0, stale_goal_s=DEFAULT_STALE_GOAL_S,
    ))
    assert code == 1
    err = capsys.readouterr().err
    assert "does not exist" in err
    assert "pdone" in err
    assert "state.db" in err


def test_stale_zero_turn_active_goal_is_ignored(tmp_path: Path, caplog) -> None:
    db = tmp_path / "state.db"
    _write_db(db, goals=[("goal:stale-zero", _goal(created_at=NOW - 30 * DAY))])
    caplog.set_level(logging.INFO, logger="scripts.deploy.nemo.gate")
    snap = inspect_db("pdone", db, NOW)
    assert snap.live_goals == 0
    assert snap.quiet(NOW, 90) is True
    assert "goal:stale-zero" in caplog.text


def test_recent_zero_turn_active_goal_still_blocks(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _write_db(db, goals=[("goal:recent-zero", _goal(created_at=NOW - DAY))])
    snap = inspect_db("pdone", db, NOW)
    assert snap.live_goals == 1
    assert snap.quiet(NOW, 90) is False


def test_turned_goal_without_last_activity_still_blocks(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _write_db(db, goals=[("goal:turned", _goal(turns_used=1, created_at=NOW - 30 * DAY))])
    snap = inspect_db("pdone", db, NOW)
    assert snap.live_goals == 1
    assert snap.quiet(NOW, 90) is False


def test_stale_zero_turn_with_recent_last_turn_still_blocks(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _write_db(db, goals=[("goal:updated", _goal(
        created_at=NOW - 30 * DAY, last_turn_at=NOW - DAY,
    ))])
    snap = inspect_db("pdone", db, NOW)
    assert snap.live_goals == 1


def test_stale_goal_threshold_is_configurable(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    created = NOW - 3 * DAY
    _write_db(db, goals=[("goal:three-days", _goal(created_at=created))])
    assert inspect_db("pdone", db, NOW).live_goals == 1
    assert inspect_db("pdone", db, NOW, stale_goal_s=2 * DAY).live_goals == 0
    assert inspect_db("pdone", db, NOW, stale_goal_s=DEFAULT_STALE_GOAL_S).live_goals == 1


def test_idle_multi_turn_goal_is_ignored(tmp_path: Path, caplog) -> None:
    db = tmp_path / "state.db"
    _write_db(db, goals=[("goal:idle-turned", _goal(
        turns_used=1, created_at=NOW - 90 * DAY, last_turn_at=NOW - 90 * DAY,
    ))])
    caplog.set_level(logging.INFO, logger="scripts.deploy.nemo.gate")
    snap = inspect_db("pdone", db, NOW)
    assert snap.live_goals == 0
    assert snap.quiet(NOW, 90) is True
    assert "goal:idle-turned" in caplog.text
    assert "90.0d ago" in caplog.text


def test_recent_multi_turn_goal_blocks(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _write_db(db, goals=[("goal:busy", _goal(
        turns_used=5, created_at=NOW - 90 * DAY, last_turn_at=NOW - DAY,
    ))])
    snap = inspect_db("pdone", db, NOW)
    assert snap.live_goals == 1
    assert snap.quiet(NOW, 90) is False


def test_idle_multi_turn_threshold_is_configurable(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _write_db(db, goals=[("goal:turned", _goal(
        turns_used=2, created_at=NOW - 30 * DAY, last_turn_at=NOW - 3 * DAY,
    ))])
    assert inspect_db("pdone", db, NOW).live_goals == 1
    assert inspect_db("pdone", db, NOW, stale_goal_s=2 * DAY).live_goals == 0


def test_goal_with_live_lease_blocks_regardless_of_age(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _write_db(
        db,
        goals=[("goal:leased", _goal(turns_used=1, created_at=NOW - 90 * DAY, last_turn_at=NOW - 90 * DAY))],
        turn_leases=[("leased", NOW + 60)],
    )
    assert inspect_db("pdone", db, NOW).live_goals == 1
    assert inspect_db("pdone", db, NOW, stale_goal_s=1.0).live_goals == 1


def test_expired_lease_does_not_pin_an_idle_goal(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _write_db(
        db,
        goals=[("goal:was-leased", _goal(turns_used=1, created_at=NOW - 90 * DAY, last_turn_at=NOW - 90 * DAY))],
        turn_leases=[("was-leased", NOW - 60)],
    )
    snap = inspect_db("pdone", db, NOW)
    assert snap.leases == 0
    assert snap.live_goals == 0


def test_gate_does_not_write_goal_state(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    goals = [
        ("goal:idle", _goal(turns_used=1, last_turn_at=NOW - 90 * DAY)),
        ("goal:busy", _goal(turns_used=1, last_turn_at=NOW - 60)),
    ]
    _write_db(db, goals=goals)
    before = db.read_bytes()
    inspect_db("pdone", db, NOW)
    assert db.read_bytes() == before


def test_poll_treats_stale_zero_turn_goals_as_quiet(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    _write_db(
        home / "profiles" / "pdone" / "state.db",
        goals=[("goal:stale-zero", _goal(created_at=NOW - 30 * DAY))],
    )
    clock, sleep = _frozen_clock()
    ok, snaps = poll_until_quiet(
        home, ("pdone",), quiet_s=90, poll_s=1, timeout_s=1,
        now_fn=lambda: NOW, sleep_fn=sleep, clock_fn=clock, busy_fn=_socket_idle,
    )
    assert ok is True
    assert snaps[0].live_goals == 0


def _sql(path: Path, statements: list[tuple[str, tuple]]) -> None:
    conn = sqlite3.connect(path)
    for sql, params in statements:
        conn.execute(sql, params)
    conn.commit()
    conn.close()


def _quiet_db(path: Path) -> None:
    _write_db(path, message_at=NOW - 1000)


def _poll(home: Path, **extra):
    clock, sleep = _frozen_clock()
    return poll_until_quiet(
        home, ("pdone",), quiet_s=90, poll_s=1, timeout_s=0,
        now_fn=lambda: NOW, sleep_fn=sleep, clock_fn=clock, busy_fn=_socket_idle, **extra,
    )


def test_gate_blocks_on_a_queued_or_started_admission(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    db = home / "profiles" / "pdone" / "state.db"
    _quiet_db(db)
    _sql(db, [
        ("CREATE TABLE session_admissions (status TEXT, target_session_id TEXT)", ()),
        ("INSERT INTO session_admissions VALUES ('queued', 's')", ()),
        ("ALTER TABLE messages ADD COLUMN session_id TEXT", ()),
        ("INSERT INTO messages (timestamp, session_id) VALUES (?, 's')", (NOW - 120,)),
    ])
    ok, snaps = _poll(home)
    assert ok is False and snaps[0].admissions == 1

    _sql(db, [("UPDATE session_admissions SET status = 'started'", ())])
    ok, snaps = _poll(home)
    assert ok is False and snaps[0].admissions == 1

    _sql(db, [("UPDATE session_admissions SET status = 'terminal'", ())])
    ok, snaps = _poll(home)
    assert ok is True and snaps[0].admissions == 0


def test_gate_ignores_a_stale_unknown_admission_and_blocks_on_a_fresh_one(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    db = home / "profiles" / "pdone" / "state.db"
    _quiet_db(db)
    _sql(db, [
        ("CREATE TABLE session_admissions (status TEXT, target_session_id TEXT)", ()),
        ("INSERT INTO session_admissions VALUES ('unknown', 'old')", ()),
        ("ALTER TABLE messages ADD COLUMN session_id TEXT", ()),
        ("INSERT INTO messages (timestamp, session_id) VALUES (?, 'old')", (NOW - STALE_INFLIGHT_S - 10,)),
    ])
    ok, snaps = _poll(home)
    assert ok is True and snaps[0].admissions == 0

    _sql(db, [("INSERT INTO messages (timestamp, session_id) VALUES (?, 'old')", (NOW - 120,))])
    ok, snaps = _poll(home)
    assert ok is False and snaps[0].admissions == 1

    _sql(db, [
        ("DELETE FROM messages WHERE timestamp > ?", (NOW - 1000,)),
        ("DELETE FROM session_admissions", ()),
        ("INSERT INTO session_admissions VALUES ('unknown', NULL)", ()),
    ])
    ok, snaps = _poll(home)
    assert ok is True and snaps[0].admissions == 0


def _pending_admission(db: Path, *, status: str, session_id: str, seen_at: float, seq: int,
                       owner_epoch: int | None = None, current_epoch: int | None = None,
                       payload: str = "") -> None:
    _sql(db, [
        ("ALTER TABLE messages ADD COLUMN session_id TEXT", ()),
        (
            "CREATE TABLE session_admissions ("
            "seq INTEGER, status TEXT, target_session_id TEXT, owner_epoch INTEGER, payload_json TEXT)",
            (),
        ),
        (
            "INSERT INTO session_admissions VALUES (?, ?, ?, ?, ?)",
            (seq, status, session_id, owner_epoch, payload),
        ),
        ("INSERT INTO messages (timestamp, session_id) VALUES (?, ?)", (seen_at, session_id)),
    ])
    if current_epoch is not None:
        _sql(db, [
            ("CREATE TABLE runtime_epoch (singleton INTEGER, epoch INTEGER)", ()),
            ("INSERT INTO runtime_epoch VALUES (1, ?)", (current_epoch,)),
        ])


def test_stale_queued_admission_is_not_busy(tmp_path: Path, caplog) -> None:
    """Regression: nemo seq 165 stayed queued from October and pinned a deploy the busy verb called idle."""
    home = tmp_path / "hermes"
    db = home / "profiles" / "pdone" / "state.db"
    _quiet_db(db)
    secret = "sk-live-do-not-log"
    session_id = "20261008_064019_bde54cd8"
    seen_at = NOW - STALE_INFLIGHT_S - 10
    _pending_admission(
        db, status="queued", session_id=session_id, seen_at=seen_at, seq=165,
        owner_epoch=18, current_epoch=40, payload=secret,
    )
    caplog.set_level(logging.INFO, logger="scripts.deploy.nemo.gate")
    ok, snaps = _poll(home)
    assert ok is True and snaps[0].admissions == 0
    assert "seq=165" in caplog.text
    assert "status=queued" in caplog.text
    assert f"age={STALE_INFLIGHT_S + 10:.0f}s" in caplog.text
    assert secret not in caplog.text
    assert session_id not in caplog.text


def test_fresh_queued_admission_is_busy_even_with_an_old_owner_epoch(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    db = home / "profiles" / "pdone" / "state.db"
    _quiet_db(db)
    _pending_admission(
        db, status="queued", session_id="s", seen_at=NOW - 120, seq=1,
        owner_epoch=18, current_epoch=40,
    )
    ok, snaps = _poll(home)
    assert ok is False and snaps[0].admissions == 1


def test_stale_started_admission_is_not_busy(tmp_path: Path, caplog) -> None:
    home = tmp_path / "hermes"
    db = home / "profiles" / "pdone" / "state.db"
    _quiet_db(db)
    seen_at = NOW - STALE_INFLIGHT_S - 10
    _pending_admission(
        db, status="started", session_id="old-start", seen_at=seen_at, seq=166,
        owner_epoch=18, current_epoch=40,
    )
    caplog.set_level(logging.INFO, logger="scripts.deploy.nemo.gate")
    ok, snaps = _poll(home)
    assert ok is True and snaps[0].admissions == 0
    assert "seq=166" in caplog.text
    assert "status=started" in caplog.text
    assert f"age={STALE_INFLIGHT_S + 10:.0f}s" in caplog.text


def test_current_epoch_admission_is_busy_even_when_the_session_is_old(tmp_path: Path) -> None:
    """Same rule as unknown: the live gateway epoch keeps an old row in flight."""
    home = tmp_path / "hermes"
    db = home / "profiles" / "pdone" / "state.db"
    _quiet_db(db)
    _pending_admission(
        db, status="queued", session_id="old", seen_at=NOW - STALE_INFLIGHT_S - 10, seq=9,
        owner_epoch=18, current_epoch=18,
    )
    for status in ("queued", "started", "unknown"):
        _sql(db, [("UPDATE session_admissions SET status = ?", (status,))])
        ok, snaps = _poll(home)
        assert ok is False and snaps[0].admissions == 1, status

    _sql(db, [("UPDATE session_admissions SET owner_epoch = 17", ())])
    ok, snaps = _poll(home)
    assert ok is True and snaps[0].admissions == 0


def test_gate_blocks_on_a_non_terminal_delegation(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    db = home / "profiles" / "pdone" / "state.db"
    _quiet_db(db)
    _sql(db, [
        ("CREATE TABLE async_delegations (state TEXT)", ()),
        ("INSERT INTO async_delegations VALUES ('running')", ()),
    ])
    ok, snaps = _poll(home)
    assert ok is False and snaps[0].delegations == 1

    for state in ("stalling", "finalizing"):
        _sql(db, [("UPDATE async_delegations SET state = ?", (state,))])
        ok, snaps = _poll(home)
        assert ok is False and snaps[0].delegations == 1

    _sql(db, [("UPDATE async_delegations SET state = 'completed'", ())])
    ok, snaps = _poll(home)
    assert ok is True and snaps[0].delegations == 0


def test_gate_blocks_on_a_live_subagent_and_ignores_a_stale_resumable_one(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    db = home / "profiles" / "pdone" / "state.db"
    _quiet_db(db)
    _sql(db, [
        ("CREATE TABLE resumable_subagents (state TEXT, updated_at REAL)", ()),
        ("INSERT INTO resumable_subagents VALUES ('running', ?)", (NOW,)),
    ])
    ok, snaps = _poll(home)
    assert ok is False and snaps[0].subagents == 1

    _sql(db, [("UPDATE resumable_subagents SET state = 'claimed'", ())])
    assert _poll(home)[0] is False

    _sql(db, [("UPDATE resumable_subagents SET state = 'completed'", ())])
    assert _poll(home)[0] is True

    _sql(db, [("UPDATE resumable_subagents SET state = 'resumable', updated_at = ?", (NOW - STALE_INFLIGHT_S - 5,))])
    assert _poll(home)[0] is True

    _sql(db, [("UPDATE resumable_subagents SET updated_at = ?", (NOW - 30,))])
    assert _poll(home)[0] is False

    _sql(db, [("UPDATE resumable_subagents SET updated_at = NULL", ())])
    ok, snaps = _poll(home)
    assert ok is False and snaps[0].subagents == 1


def test_an_unreachable_gateway_is_busy(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    _quiet_db(home / "profiles" / "pdone" / "state.db")
    clock, sleep = _frozen_clock()
    ok, snaps = poll_until_quiet(
        home, ("pdone",), quiet_s=90, poll_s=1, timeout_s=0,
        now_fn=lambda: NOW, sleep_fn=sleep, clock_fn=clock,
    )
    assert ok is False
    assert snaps[0].gateway_busy is True
    assert clock() == 0.0


def test_cmd_gate_exits_75_when_the_wait_expires(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    _quiet_db(home / "profiles" / "pdone" / "state.db")
    code = cmd_gate(Namespace(
        hermes_home=str(home), profiles=["pdone"], quiet=90.0, poll=1.0,
        timeout=0.0, stale_goal_s=DEFAULT_STALE_GOAL_S,
    ))
    assert code == 75


def _answer(home: Path, response: dict) -> None:
    home.mkdir(parents=True, exist_ok=True)
    direct = home / "gateway.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(direct))
    except OSError:
        server.close()
        short = Path(tempfile.mkdtemp(prefix="hermes-gw-")) / "s"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(short))
        os.chmod(short, 0o600)
        (home / "gateway.sock.path").write_text(str(short), encoding="utf-8")
    else:
        direct.chmod(0o600)
    server.listen(4)
    server.settimeout(0.5)

    def _loop() -> None:
        while True:
            try:
                conn, _addr = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                try:
                    conn.recv(65536)
                    conn.sendall((json.dumps(response) + "\n").encode())
                except OSError:
                    continue

    threading.Thread(target=_loop, daemon=True).start()


@pytest.mark.platforms("linux", "macos")
def test_a_gateway_that_predates_busy_is_not_busy_and_any_other_error_is(tmp_path: Path) -> None:
    home = tmp_path / "hermes"
    profile = home / "profiles" / "pdone"
    _quiet_db(profile / "state.db")
    _answer(profile, {"ok": False, "error": "unknown verb: 'busy'"})
    clock, sleep = _frozen_clock()
    ok, snaps = poll_until_quiet(
        home, ("pdone",), quiet_s=90, poll_s=1, timeout_s=0,
        now_fn=lambda: NOW, sleep_fn=sleep, clock_fn=clock,
    )
    assert ok is True and snaps[0].gateway_busy is False

    other = tmp_path / "other"
    _quiet_db(other / "profiles" / "pdone" / "state.db")
    _answer(other / "profiles" / "pdone", {"ok": False, "error": "RuntimeError: busy snapshot did not return"})
    ok, snaps = poll_until_quiet(
        other, ("pdone",), quiet_s=90, poll_s=1, timeout_s=0,
        now_fn=lambda: NOW, sleep_fn=sleep, clock_fn=clock,
    )
    assert ok is False and snaps[0].gateway_busy is True
