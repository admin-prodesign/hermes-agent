"""Catch-up for cron jobs that fail while an outside dependency is down.

Pure-data contracts: injected clocks and probes, no network. Covers the
classifier, the three ``catch_up`` policies, recovery gating, one-at-a-time
dispatch, ledger dedupe, slot-key passing, and the rare-job never-pause rule.
"""

from __future__ import annotations

import concurrent.futures
import threading
import time
from datetime import timedelta

import pytest

from cron import jobs
from cron import recovery_check
from cron import scheduler
from cron.scheduler_prompt import _build_job_prompt
from cron.dependency_outage import (
    MAX_CATCH_UP_ATTEMPTS,
    MAX_CATCH_UP_SLOTS,
    catch_up_policy,
    is_transient_dependency_failure,
    mark_pending_catch_up,
    rare_job_must_not_pause,
    settle_pending_catch_up,
)
from cron.executions import (
    create_execution,
    finish_execution,
    list_executions,
    mark_execution_running,
)
from cron.occurrences import completed_occurrence, pending_catch_up_slots, slot_env_for_job
from cron.recovery_check import _bitwarden_host, _mattermost_url, _probe_bitwarden, run_recovery_check


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "scripts").mkdir()
    (tmp_path / "config.yaml").write_text("cron:\n  catch_up_outage: true\n", encoding="utf-8")
    with jobs.use_cron_store(tmp_path / "cron"):
        yield tmp_path


# --- classifier ---------------------------------------------------------------------------


@pytest.mark.parametrize("error", [
    "socket.gaierror: [Errno -2] Name or service not known",
    "curl: (6) Could not resolve host: oauth2.googleapis.com",
    "Temporary failure in name resolution",
    "Network is unreachable",
    "Connection refused",
    "ConnectError: [Errno 111] Connection refused",
    "Connection timed out",
    "Read timed out",
    "gog: unreachable: dial tcp: lookup www.googleapis.com",
    "bws: failed to connect to api.bitwarden.com: Connection refused",
    "Mattermost unreachable: connection timed out",
    "bitwarden timeout talking to api",
    "dial tcp 1.2.3.4:443: connect: connection refused",
    "lookup mattermost.local: no such host",
    "Script exited with code 1\nstderr:\nCould not resolve host: mattermost.local",
    "Script exited with code 1\nstderr:\nTraceback (most recent call last):\n"
    "  File \"job.py\", line 1, in <module>\nConnection timed out",
    'Get "https://sheets.googleapis.com/v1/x": round trip base token source: '
    'Post "https://oauth2.googleapis.com/token": context deadline exceeded '
    "(Client.Timeout exceeded while awaiting headers)",
    "Failed to establish a new connection",
    "ECONNREFUSED",
    "dial tcp 1.2.3.4:443: connect: ECONNREFUSED",
    "read tcp: ETIMEDOUT",
    "lookup api.bitwarden.com: EAI_AGAIN",
    "getaddrinfo ENOTFOUND oauth2.googleapis.com",
    'Post "https://oauth2.googleapis.com/token": context deadline exceeded',
    "temporary DNS resolution failure",
    "timeout awaiting response headers",
    "error connecting to sheets.example.test",
    "NameResolutionError: Failed to resolve",
])
def test_classifier_counts_dependency_outages(error):
    assert is_transient_dependency_failure(error) is True


@pytest.mark.parametrize("error", [
    "Script exited with code 1",
    "Script exited with code 2\nstderr:\nValueError: bad json",
    "Traceback (most recent call last):\n  File \"job.py\", line 1, in <module>\nZeroDivisionError",
    "Script timed out after 3600s: /tmp/job.py",
    "Permission denied: /var/run/job.lock",
    "No such file or directory: config.yaml",
    "JSONDecodeError: Expecting value",
    "ordinary failure",
    "failed to resolve the template",
    "the request timed out waiting for the lock",
    "logging finished",
    "gog finished the export\nlater the printer timed out",
    "gog usage: [--timeout]",
    "bws --timeout: unknown flag",
    "mattermost config: timeout_seconds must be int",
    "context deadline exceeded",
    "CalledProcessError: Command gog sheets get failed",
    "error connecting to the database",
    "error connecting to",
    "",
    None,
])
def test_classifier_rejects_ordinary_script_errors(error):
    assert is_transient_dependency_failure(error) is False


# --- policy field -------------------------------------------------------------------------


def test_catch_up_policy_defaults_to_once_and_accepts_aliases(home):
    once = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    queued = jobs.create_job(prompt="digest", schedule="every 1h", deliver="local", catch_up="queue")
    skipped = jobs.create_job(prompt="stale", schedule="every 1h", deliver="local", catch_up="skip")
    flagged = jobs.create_job(prompt="flag", schedule="every 1h", deliver="local", catch_up=True)

    assert catch_up_policy(once) == "once"
    assert catch_up_policy(queued) == "queue"
    assert jobs.get_job(queued["id"])["catch_up"] == "queue"
    assert catch_up_policy(skipped) == "skip"
    assert catch_up_policy(flagged) == "once"


def test_catch_up_rejects_unknown_policy(home):
    with pytest.raises(ValueError, match="catch_up"):
        jobs.create_job(prompt="x", schedule="every 1h", deliver="local", catch_up="sometimes")
    job = jobs.create_job(prompt="x", schedule="every 1h", deliver="local")
    with pytest.raises(ValueError, match="catch_up"):
        jobs.update_job(job["id"], {"catch_up": "later"})


def test_once_coalesces_failed_slots_and_queue_keeps_each(home):
    once = jobs.create_job(prompt="once", schedule="0 9 * * *", deliver="local", catch_up="once")
    queued = jobs.create_job(prompt="queue", schedule="0 9 * * *", deliver="local", catch_up="queue")
    skipped = jobs.create_job(prompt="skip", schedule="0 9 * * *", deliver="local", catch_up="skip")
    first = "2026-12-27T09:00:00+00:00"
    second = "2026-12-28T09:00:00+00:00"

    for job in (once, queued, skipped):
        stored = jobs.get_job(job["id"])
        mark_pending_catch_up(stored, first, error="Name or service not known")
        mark_pending_catch_up(stored, second, error="Name or service not known")
        jobs.update_job(job["id"], {"pending_catch_up": stored.get("pending_catch_up")})

    assert pending_catch_up_slots(jobs.get_job(once["id"])) == [second]
    assert pending_catch_up_slots(jobs.get_job(queued["id"])) == [first, second]
    assert pending_catch_up_slots(jobs.get_job(skipped["id"])) == []


def test_skip_policy_does_not_mark_on_outage_failure(home):
    job = jobs.create_job(prompt="skip", schedule="every 1h", deliver="local", catch_up="skip")
    parked = (jobs._hermes_now() - timedelta(seconds=5)).isoformat()
    stored = jobs.load_jobs()
    stored[0]["next_run_at"] = parked
    jobs.save_jobs(stored)
    claimed = jobs.claim_job_for_fire(job["id"], return_job=True)
    assert isinstance(claimed, dict)
    assert jobs.mark_job_run(job["id"], False, "Could not resolve host: api.bitwarden.com")
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


def test_outage_failure_marks_pending_instead_of_only_alerting(home):
    job = jobs.create_job(prompt="watch", schedule="every 1h", deliver="local", no_agent=True,
                          script="watch.py")
    parked = (jobs._hermes_now() - timedelta(seconds=5)).isoformat()
    stored = jobs.load_jobs()
    stored[0]["next_run_at"] = parked
    jobs.save_jobs(stored)
    claimed = jobs.claim_job_for_fire(job["id"], return_job=True)
    slot = claimed["_scheduled_instant"]
    assert jobs.mark_job_run(
        job["id"], False, "Script exited with code 1\nstderr:\nCould not resolve host: mattermost.local",
        expected_fire_owner=claimed["fire_claim"]["by"])
    marked = jobs.get_job(job["id"])
    assert pending_catch_up_slots(marked) == [slot]
    assert marked["state"] != "paused"
    assert marked.get("enabled", True) is True


def test_ordinary_script_error_does_not_mark_pending(home):
    job = jobs.create_job(prompt="watch", schedule="every 1h", deliver="local")
    parked = (jobs._hermes_now() - timedelta(seconds=5)).isoformat()
    stored = jobs.load_jobs()
    stored[0]["next_run_at"] = parked
    jobs.save_jobs(stored)
    claimed = jobs.claim_job_for_fire(job["id"], return_job=True)
    assert jobs.mark_job_run(
        job["id"], False, "Script exited with code 1\nstderr:\nValueError: bad row",
        expected_fire_owner=claimed["fire_claim"]["by"])
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


# --- recovery check -----------------------------------------------------------------------


def _down():
    return False


def _up():
    return True


def test_recovery_check_gates_on_probes(home):
    job = jobs.create_job(prompt="brief", schedule="0 9 * * *", deliver="local")
    stored = jobs.get_job(job["id"])
    mark_pending_catch_up(stored, "2026-12-27T09:00:00+00:00", error="dns")
    jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"]})
    dispatched = []

    ran = run_recovery_check(
        probes={"dns": _down, "google": _up, "bitwarden": _up, "mattermost": _up},
        dispatch=lambda j, slot: dispatched.append((j["id"], slot)) or True,
        force=True,
    )
    assert ran == 0
    assert dispatched == []

    ran = run_recovery_check(
        probes={"dns": _up, "google": _up, "bitwarden": _up, "mattermost": _up},
        dispatch=lambda j, slot: dispatched.append((j["id"], slot)) or True,
        force=True,
    )
    assert ran == 1
    assert dispatched == [(job["id"], "2026-12-27T09:00:00+00:00")]


def test_recovery_dispatches_one_job_at_a_time(home):
    first = jobs.create_job(prompt="a", schedule="0 9 * * *", deliver="local")
    second = jobs.create_job(prompt="b", schedule="0 10 * * *", deliver="local")
    for job, slot in (
        (first, "2026-12-27T09:00:00+00:00"),
        (second, "2026-12-27T10:00:00+00:00"),
    ):
        stored = jobs.get_job(job["id"])
        mark_pending_catch_up(stored, slot, error="dns")
        jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"]})
    dispatched = []
    probes = {"dns": _up, "google": _up, "bitwarden": _up, "mattermost": _up}

    def _dispatch(job, slot):
        dispatched.append(job["id"])
        stored = jobs.get_job(job["id"])
        settle_pending_catch_up(stored, success=True, error=None, slot=slot)
        jobs.update_job(job["id"], {"pending_catch_up": stored.get("pending_catch_up")})
        return True

    assert run_recovery_check(probes=probes, dispatch=_dispatch, force=True) == 1
    assert len(dispatched) == 1
    assert run_recovery_check(probes=probes, dispatch=_dispatch, force=True) == 1
    assert len(dispatched) == 2
    assert set(dispatched) == {first["id"], second["id"]}


def test_ledger_dedupe_skips_a_slot_that_already_completed(home):
    job = jobs.create_job(prompt="brief", schedule="0 9 * * *", deliver="local")
    slot = "2026-12-27T09:00:00+00:00"
    stored = jobs.get_job(job["id"])
    mark_pending_catch_up(stored, slot, error="dns")
    jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"]})

    execution = create_execution(job["id"], source="test", scheduled_instant=slot)
    mark_execution_running(execution["id"])
    finish_execution(execution["id"], success=True)

    dispatched = []
    ran = run_recovery_check(
        probes={"dns": _up, "google": _up, "bitwarden": _up, "mattermost": _up},
        dispatch=lambda j, s: dispatched.append(s) or True,
        force=True,
    )
    assert ran == 0
    assert dispatched == []
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


def test_slot_key_is_passed_for_the_owed_instant(home):
    job = jobs.create_job(
        prompt="weekly", schedule="0 9 * * 1", deliver="local", timezone="UTC")
    slot = "2026-12-28T09:00:00+00:00"  # Monday of ISO week 2026-W53
    env = slot_env_for_job(dict(job, _scheduled_instant=slot))
    assert env["HERMES_CRON_SCHEDULED_INSTANT"] == slot
    assert env["HERMES_CRON_SLOT_DATE"] == "2026-12-28"
    assert env["HERMES_CRON_SLOT_WEEK"] == "2026-W53"

    claimed = jobs.claim_job_for_fire(job["id"], return_job=True, catch_up_slot=slot)
    assert claimed["_scheduled_instant"] == slot
    assert claimed["_catch_up_slot"] == slot
    # Catch-up must not consume the job's natural next occurrence.
    assert jobs.get_job(job["id"])["next_run_at"] == job["next_run_at"]


def test_bitwarden_probe_skips_the_network_when_bws_is_absent(monkeypatch):
    monkeypatch.setattr(recovery_check, "find_bws", lambda **_kw: None)

    def _no_connect(*_a, **_k):
        raise AssertionError("Bitwarden probe opened a socket with no bws install")

    monkeypatch.setattr("socket.create_connection", _no_connect)
    assert _probe_bitwarden() is True


def test_rare_job_is_never_paused_after_an_outage_failure(home):
    job = jobs.create_job(prompt="daily", schedule="0 9 * * *", deliver="local",
                          no_agent=True, script="watch.py")
    assert rare_job_must_not_pause(job) is True
    parked = (jobs._hermes_now() - timedelta(seconds=5)).isoformat()
    stored = jobs.load_jobs()
    stored[0]["next_run_at"] = parked
    jobs.save_jobs(stored)
    claimed = jobs.claim_job_for_fire(job["id"], return_job=True)
    assert jobs.mark_job_run(
        job["id"], False, "Network is unreachable",
        expected_fire_owner=claimed["fire_claim"]["by"])
    after = jobs.get_job(job["id"])
    assert after["state"] != "paused"
    assert after.get("paused_at") in (None, "")
    assert after.get("enabled", True) is True
    assert pending_catch_up_slots(after)


def test_queue_missed_slots_are_recorded_for_later_dispatch(home):
    job = jobs.create_job(prompt="hourly", schedule="every 1h", deliver="local", catch_up="queue")
    stored = jobs.load_jobs()
    stored[0]["next_run_at"] = (jobs._hermes_now() - timedelta(hours=3, seconds=60)).isoformat()
    jobs.save_jobs(stored)

    due = jobs.get_due_jobs()
    assert [row["id"] for row in due] == [job["id"]]
    queued = pending_catch_up_slots(jobs.get_job(job["id"]))
    assert len(queued) >= 2


def _park_and_claim(job_id: str):
    parked = (jobs._hermes_now() - timedelta(seconds=5)).isoformat()
    stored = jobs.load_jobs()
    next(row for row in stored if row["id"] == job_id)["next_run_at"] = parked
    jobs.save_jobs(stored)
    claimed = jobs.claim_job_for_fire(job_id, return_job=True)
    assert isinstance(claimed, dict)
    return claimed


def test_marking_catch_up_never_unpauses_a_paused_job(home):
    job = jobs.create_job(prompt="daily", schedule="0 9 * * *", deliver="local")
    jobs.pause_job(job["id"], reason="operator hold")
    stored = jobs.get_job(job["id"])
    assert stored["state"] == "paused"
    mark_pending_catch_up(stored, "2026-12-27T09:00:00+00:00", error="dns")
    jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"]})
    after = jobs.get_job(job["id"])
    assert after["state"] == "paused"
    assert after.get("paused_reason") == "operator hold"
    assert after.get("enabled", True) is False or after["state"] == "paused"


def test_pending_error_is_sanitized(home):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    stored = jobs.get_job(job["id"])
    secret = "Authorization: Bearer sk-live-secret-token-value"
    mark_pending_catch_up(stored, "2026-12-27T09:00:00+00:00", error=secret)
    saved = stored["pending_catch_up"]["error"]
    assert "sk-live-secret-token-value" not in saved


def test_outage_catch_up_stays_off_until_the_config_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    with jobs.use_cron_store(tmp_path / "cron"):
        job = jobs.create_job(prompt="watch", schedule="every 1h", deliver="local")
        claimed = _park_and_claim(job["id"])
        assert jobs.mark_job_run(
            job["id"], False, "Could not resolve host: api.bitwarden.com",
            expected_fire_owner=claimed["fire_claim"]["by"])
        assert pending_catch_up_slots(jobs.get_job(job["id"])) == []
        stored = jobs.get_job(job["id"])
        mark_pending_catch_up(stored, claimed["_scheduled_instant"], error="dns")
        jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"]})
        dispatched = []
        ran = run_recovery_check(
            probes={"dns": _up, "google": _up, "bitwarden": _up, "mattermost": _up},
            dispatch=lambda j, slot: dispatched.append(slot) or True,
            force=True,
        )
        assert ran == 0
        assert dispatched == []


def test_skip_policy_drops_a_mark_before_recovery(home):
    job = jobs.create_job(prompt="brief", schedule="0 9 * * *", deliver="local")
    stored = jobs.get_job(job["id"])
    mark_pending_catch_up(stored, "2026-12-27T09:00:00+00:00", error="dns")
    jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"], "catch_up": "skip"})
    dispatched = []
    ran = run_recovery_check(
        probes={"dns": _up, "google": _up, "bitwarden": _up, "mattermost": _up},
        dispatch=lambda j, slot: dispatched.append(slot) or True,
        force=True,
    )
    assert ran == 0
    assert dispatched == []
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


def test_recovery_gives_up_after_the_attempt_cap(home):
    job = jobs.create_job(prompt="brief", schedule="0 9 * * *", deliver="local")
    stored = jobs.get_job(job["id"])
    mark_pending_catch_up(stored, "2026-12-27T09:00:00+00:00", error="dns")
    stored["pending_catch_up"]["attempts"] = MAX_CATCH_UP_ATTEMPTS
    jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"]})
    dispatched = []
    ran = run_recovery_check(
        probes={"dns": _up, "google": _up, "bitwarden": _up, "mattermost": _up},
        dispatch=lambda j, slot: dispatched.append(slot) or True,
        force=True,
    )
    after = jobs.get_job(job["id"])
    assert ran == 0
    assert dispatched == []
    assert pending_catch_up_slots(after) == []
    assert after["state"] != "paused"
    assert after.get("enabled", True) is True


def test_recovery_expires_a_stale_mark(home):
    job = jobs.create_job(prompt="brief", schedule="0 9 * * *", deliver="local")
    stored = jobs.get_job(job["id"])
    mark_pending_catch_up(stored, "2026-12-27T09:00:00+00:00", error="dns")
    old = (jobs._hermes_now() - timedelta(hours=25)).isoformat()
    stored["pending_catch_up"]["marked_at"] = old
    jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"]})
    ran = run_recovery_check(
        probes={"dns": _up, "google": _up, "bitwarden": _up, "mattermost": _up},
        dispatch=lambda j, slot: True,
        force=True,
    )
    assert ran == 0
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


def test_queue_cap_keeps_the_oldest_slots(home):
    job = jobs.create_job(prompt="hourly", schedule="every 1h", deliver="local", catch_up="queue")
    stored = jobs.get_job(job["id"])
    slots = [f"2026-12-27T{hour:02d}:00:00+00:00" for hour in range(MAX_CATCH_UP_SLOTS + 2)]
    for slot in slots:
        mark_pending_catch_up(stored, slot, error="dns")
    assert pending_catch_up_slots(stored) == slots[:MAX_CATCH_UP_SLOTS]


def test_recovery_picks_the_oldest_attempt_first(home):
    first = jobs.create_job(prompt="a", schedule="0 9 * * *", deliver="local")
    second = jobs.create_job(prompt="b", schedule="0 10 * * *", deliver="local")
    now = jobs._hermes_now()
    for job, slot, marked in (
        (second, "2026-12-27T10:00:00+00:00", (now - timedelta(hours=1)).isoformat()),
        (first, "2026-12-27T09:00:00+00:00", (now - timedelta(hours=2)).isoformat()),
    ):
        stored = jobs.get_job(job["id"])
        mark_pending_catch_up(stored, slot, error="dns")
        stored["pending_catch_up"]["marked_at"] = marked
        stored["pending_catch_up"]["next_attempt_at"] = marked
        jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"]})
    dispatched = []
    run_recovery_check(
        probes={"dns": _up, "google": _up, "bitwarden": _up, "mattermost": _up},
        dispatch=lambda j, slot: dispatched.append(j["id"]) or True,
        force=True,
    )
    assert dispatched == [first["id"]]


def test_recovery_run_keeps_schedule_and_does_not_count_an_extra_occurrence(home):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local",
                          no_agent=True, script="watch.py")
    claimed = _park_and_claim(job["id"])
    slot = claimed["_scheduled_instant"]
    assert claimed["fire_claim"]["scheduled_instant"] == slot
    assert jobs.mark_job_run(
        job["id"], False, "Network is unreachable",
        expected_fire_owner=claimed["fire_claim"]["by"])
    failed = jobs.get_job(job["id"])
    assert pending_catch_up_slots(failed) == [slot]
    assert completed_occurrence(failed, slot) is False
    next_run = failed["next_run_at"]
    completed = (failed.get("repeat") or {}).get("completed", 0)

    recovered = jobs.claim_job_for_fire(job["id"], return_job=True, catch_up_slot=slot)
    assert isinstance(recovered, dict)
    assert jobs.get_job(job["id"])["next_run_at"] == next_run
    execution = create_execution(job["id"], source="catch_up", scheduled_instant=slot)
    mark_execution_running(execution["id"])
    finish_execution(execution["id"], success=True)
    assert jobs.mark_job_run(
        job["id"], True, expected_fire_owner=recovered["fire_claim"]["by"],
        execution_id=execution["id"])
    after = jobs.get_job(job["id"])
    assert after["next_run_at"] == next_run
    assert (after.get("repeat") or {}).get("completed", 0) == completed
    assert pending_catch_up_slots(after) == []
    assert completed_occurrence(after, slot) is True
    assert list_executions(job_id=job["id"])


def test_delivery_only_failure_does_not_mark_or_rerun(home):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    assert jobs.mark_job_run(
        job["id"], True, delivery_error="Mattermost send failed",
        expected_fire_owner=claimed["fire_claim"]["by"])
    after = jobs.get_job(job["id"])
    assert after["last_status"] == "delivery_failed"
    assert pending_catch_up_slots(after) == []


def test_normal_fire_stamps_scheduled_instant(home):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    assert claimed["fire_claim"].get("scheduled_instant")
    assert claimed.get("_scheduled_instant") == claimed["fire_claim"]["scheduled_instant"]

    parked = claimed["fire_claim"]["scheduled_instant"]
    jobs.mark_job_run(job["id"], True, expected_fire_owner=claimed["fire_claim"]["by"])
    stored = jobs.load_jobs()
    stored[0]["next_run_at"] = parked
    jobs.save_jobs(stored)
    due = jobs.get_due_jobs()
    assert due and due[0]["id"] == job["id"]
    jobs.advance_next_runs([job["id"]])
    after_advance = jobs.claim_job_for_fire(job["id"], return_job=True)
    assert after_advance["fire_claim"]["scheduled_instant"] == parked


def test_queued_slots_use_the_job_timezone_and_persist(home):
    job = jobs.create_job(
        prompt="hourly", schedule="every 1h", deliver="local",
        catch_up="queue", timezone="Asia/Tokyo")
    stored = jobs.load_jobs()
    stored[0]["next_run_at"] = (jobs._hermes_now() - timedelta(hours=3, seconds=60)).isoformat()
    jobs.save_jobs(stored)
    assert jobs.get_due_jobs()
    persisted = jobs.get_job(job["id"]).get("pending_catch_up")
    assert isinstance(persisted, dict)
    assert pending_catch_up_slots(jobs.get_job(job["id"]))
    first = stored[0]["next_run_at"]
    assert jobs.compute_next_run(job["schedule"], first, timezone=job) == jobs.compute_next_run(
        job["schedule"], first, timezone=job["timezone"])


def test_mattermost_probe_reads_the_scoped_url(home, monkeypatch):
    monkeypatch.setattr(
        recovery_check, "get_scoped_secret",
        lambda name, default=None, **_kw: "https://mm.example.test" if name == "MATTERMOST_URL" else default)
    assert _mattermost_url() == "https://mm.example.test"


def test_bitwarden_probe_honors_bws_server_url(home, monkeypatch):
    monkeypatch.setattr(
        recovery_check, "get_scoped_secret",
        lambda name, default=None, **_kw: "https://vault.example.test" if name == "BWS_SERVER_URL" else default)
    host, port = _bitwarden_host()
    assert host == "vault.example.test"
    assert port == 443


def test_probe_budget_stops_before_a_later_probe(monkeypatch):
    calls = []
    clock = {"now": 0.0}

    def _mono():
        return clock["now"]

    def _slow():
        calls.append("slow")
        clock["now"] += 9
        return True

    def _later():
        calls.append("later")
        return True

    monkeypatch.setattr(recovery_check.time, "monotonic", _mono)
    assert recovery_check.probes_pass({"slow": _slow, "later": _later}, budget=8) is False
    assert calls == ["slow"]


def test_tick_reruns_a_failed_no_agent_script_once_with_the_slot_key(home, monkeypatch):
    script = home / "scripts" / "catch.py"
    script.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "home = Path(os.environ['HERMES_HOME'])\n"
        "log = home / 'runs.txt'\n"
        "slot = os.environ.get('HERMES_CRON_SLOT_DATE', '')\n"
        "with log.open('a', encoding='utf-8') as handle:\n"
        "    handle.write(slot + '\\n')\n"
        "flag = home / 'fail-once'\n"
        "if flag.exists():\n"
        "    flag.unlink()\n"
        "    sys.stderr.write('Could not resolve host: mattermost.local\\n')\n"
        "    sys.exit(1)\n"
        "print('ok')\n",
        encoding="utf-8")
    (home / "fail-once").write_text("1", encoding="utf-8")
    monkeypatch.setattr(scheduler, "_hermes_home", home)
    monkeypatch.setattr(scheduler, "_sweep_mcp_orphans", lambda: None)
    monkeypatch.setattr(recovery_check, "probes_pass", lambda *_a, **_k: True)
    scheduler._running_job_ids.clear()

    job = jobs.create_job(
        prompt=None, schedule="every 1h", name="script", script="catch.py",
        no_agent=True, deliver="local")
    parked = (jobs._hermes_now() - timedelta(seconds=5)).replace(microsecond=0).isoformat()
    stored = jobs.load_jobs()
    stored[0]["next_run_at"] = parked
    jobs.save_jobs(stored)

    assert scheduler.tick(verbose=False, headless=True) == 1
    failed = jobs.get_job(job["id"])
    assert failed["last_status"] == "error"
    owed = pending_catch_up_slots(failed)
    assert owed
    next_run = failed["next_run_at"]

    assert scheduler.tick(verbose=False, headless=True) == 1
    recovered = jobs.get_job(job["id"])
    assert recovered["last_status"] == "ok"
    assert pending_catch_up_slots(recovered) == []
    assert recovered["next_run_at"] == next_run
    lines = (home / "runs.txt").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[1]

    assert scheduler.tick(verbose=False, headless=True) == 0
    assert (home / "runs.txt").read_text(encoding="utf-8").splitlines() == lines


def test_hung_probe_returns_within_the_budget_and_does_not_start_another():
    release = threading.Event()
    starts = {"n": 0}

    def _hang():
        starts["n"] += 1
        release.wait(30)
        return True

    try:
        started = time.monotonic()
        assert recovery_check.probes_pass({"hang": _hang}, budget=0.4) is False
        assert time.monotonic() - started < 2
        assert starts["n"] == 1

        started = time.monotonic()
        assert recovery_check.probes_pass({"hang": _hang}, budget=0.4) is False
        assert time.monotonic() - started < 2
        assert starts["n"] == 1
    finally:
        release.set()


def test_tick_housekeeping_survives_a_malformed_mark_with_the_switch_off(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "scripts").mkdir()
    (tmp_path / "config.yaml").write_text("cron:\n  catch_up_outage: false\n", encoding="utf-8")
    (tmp_path / "scripts" / "ok.py").write_text("print('ok')\n", encoding="utf-8")
    monkeypatch.setattr(scheduler, "_hermes_home", tmp_path)
    monkeypatch.setattr(scheduler, "_sweep_mcp_orphans", lambda: None)
    scheduler._running_job_ids.clear()

    with jobs.use_cron_store(tmp_path / "cron"):
        job = jobs.create_job(
            prompt=None, schedule="every 1h", name="ok", script="ok.py",
            no_agent=True, deliver="local")
        parked = (jobs._hermes_now() - timedelta(seconds=5)).replace(microsecond=0).isoformat()
        stored = jobs.load_jobs()
        stored[0]["next_run_at"] = parked
        stored[0]["pending_catch_up"] = {
            "slots": ["2026-12-27T09:00:00+00:00"],
            "attempts": "nope",
            "marked_at": "not-a-date",
        }
        jobs.save_jobs(stored)

        assert scheduler.tick(verbose=False, headless=True) == 1
        assert jobs.get_job(job["id"])["last_status"] == "ok"


def test_scheduled_slot_prompt_line_stays_off_until_the_outage_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("cron:\n  catch_up_outage: false\n", encoding="utf-8")
    job = {
        "prompt": "brief",
        "timezone": "UTC",
        "_scheduled_instant": "2026-12-28T09:00:00+00:00",
    }
    prompt = _build_job_prompt(job)
    assert prompt is not None
    assert "[CURRENT RUN TIME:" in prompt
    assert "[SCHEDULED SLOT:" not in prompt

    (tmp_path / "config.yaml").write_text("cron:\n  catch_up_outage: true\n", encoding="utf-8")
    prompt = _build_job_prompt(job)
    assert prompt is not None
    assert "[SCHEDULED SLOT: 2026-12-28T09:00:00+00:00 DATE 2026-12-28 WEEK 2026-W53]" in prompt


def test_a_refused_recovery_submit_does_not_count_an_attempt(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    stored = jobs.get_job(job["id"])
    mark_pending_catch_up(stored, "2026-12-27T09:00:00+00:00", error="dns")
    jobs.update_job(job["id"], {
        "pending_catch_up": stored["pending_catch_up"],
        "next_run_at": (jobs._hermes_now() + timedelta(hours=1)).isoformat(),
    })
    monkeypatch.setattr(scheduler, "_hermes_home", home)
    monkeypatch.setattr(scheduler, "_sweep_mcp_orphans", lambda: None)
    monkeypatch.setattr(recovery_check, "probes_pass", lambda *_a, **_k: True)
    monkeypatch.setattr(scheduler, "_submit_with_guard", lambda *_a, **_k: None)
    scheduler._running_job_ids.clear()

    assert scheduler.tick(verbose=False, headless=False) == 0
    pending = jobs.get_job(job["id"]).get("pending_catch_up")
    assert isinstance(pending, dict)
    assert int(pending.get("attempts") or 0) == 0


def _probe_table(up: bool, calls: list | None = None):
    def _probe():
        if calls is not None:
            calls.append(1)
        return up
    return {"dns": _probe, "google": _probe, "bitwarden": _probe, "mattermost": _probe}


def _confirm(home_probes):
    from cron.recovery_check import confirm_catch_up_candidates
    return confirm_catch_up_candidates(probes=home_probes, wait=True)


def test_opaque_failure_with_probes_down_is_marked_and_reruns_once(home, monkeypatch):
    from tests.waiting import wait_until

    script = home / "scripts" / "opaque.py"
    script.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "home = Path(os.environ['HERMES_HOME'])\n"
        "log = home / 'opaque-runs.txt'\n"
        "with log.open('a', encoding='utf-8') as handle:\n"
        "    handle.write(os.environ.get('HERMES_CRON_SLOT_DATE', '') + '\\n')\n"
        "flag = home / 'opaque-fail-once'\n"
        "if flag.exists():\n"
        "    flag.unlink()\n"
        "    sys.stderr.write('CalledProcessError: Command gog sheets get failed\\n')\n"
        "    sys.exit(1)\n"
        "print('ok')\n",
        encoding="utf-8")
    (home / "opaque-fail-once").write_text("1", encoding="utf-8")
    monkeypatch.setattr(scheduler, "_hermes_home", home)
    monkeypatch.setattr(scheduler, "_sweep_mcp_orphans", lambda: None)
    probes_up = {"value": False}
    monkeypatch.setattr(
        recovery_check, "DEFAULT_PROBES",
        _probe_table(False))
    monkeypatch.setattr(
        recovery_check, "probes_pass",
        lambda *_a, **_k: probes_up["value"])
    scheduler._running_job_ids.clear()

    job = jobs.create_job(
        prompt=None, schedule="every 1h", name="opaque", script="opaque.py",
        no_agent=True, deliver="local")
    parked = (jobs._hermes_now() - timedelta(seconds=5)).replace(microsecond=0).isoformat()
    stored = jobs.load_jobs()
    stored[0]["next_run_at"] = parked
    jobs.save_jobs(stored)

    assert scheduler.tick(verbose=False, headless=True) == 1
    failed = wait_until(
        lambda: jobs.get_job(job["id"]) if pending_catch_up_slots(jobs.get_job(job["id"])) else None,
        what="opaque outage failure marked for catch-up")
    assert failed["pending_catch_up"].get("source") == "probes"
    next_run = failed["next_run_at"]

    probes_up["value"] = True
    monkeypatch.setattr(recovery_check, "DEFAULT_PROBES", _probe_table(True))
    assert scheduler.tick(verbose=False, headless=True) == 1
    recovered = jobs.get_job(job["id"])
    assert recovered["last_status"] == "ok"
    assert pending_catch_up_slots(recovered) == []
    assert recovered["next_run_at"] == next_run
    lines = (home / "opaque-runs.txt").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[1]
    assert scheduler.tick(verbose=False, headless=True) == 0


def test_opaque_failure_with_probes_up_is_not_marked(home, monkeypatch):
    monkeypatch.setattr(recovery_check, "DEFAULT_PROBES", _probe_table(True))
    job = jobs.create_job(prompt="watch", schedule="every 1h", deliver="local", no_agent=True,
                          script="watch.py")
    claimed = _park_and_claim(job["id"])
    assert jobs.mark_job_run(
        job["id"], False, "Script exited with code 1",
        expected_fire_owner=claimed["fire_claim"]["by"])
    _confirm(_probe_table(True))
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


def test_burst_of_opaque_failures_shares_one_probe_round(home, monkeypatch):
    calls = []
    probes = _probe_table(False, calls)
    monkeypatch.setattr(recovery_check, "DEFAULT_PROBES", probes)
    ids = []
    for name in ("a", "b", "c"):
        job = jobs.create_job(prompt=name, schedule="every 1h", deliver="local", no_agent=True,
                              script="watch.py")
        claimed = _park_and_claim(job["id"])
        assert jobs.mark_job_run(
            job["id"], False, "Script exited with code 1",
            expected_fire_owner=claimed["fire_claim"]["by"])
        ids.append(job["id"])
    _confirm(probes)
    assert pending_catch_up_slots(jobs.get_job(ids[0]))
    assert pending_catch_up_slots(jobs.get_job(ids[1]))
    assert pending_catch_up_slots(jobs.get_job(ids[2]))
    first_round = len(calls)
    assert first_round >= 1
    _confirm(probes)
    assert len(calls) == first_round


def test_switch_off_does_no_probing_for_an_opaque_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("cron:\n  catch_up_outage: false\n", encoding="utf-8")
    calls = []

    def _boom():
        calls.append(1)
        raise AssertionError("probes must not run while catch_up_outage is off")

    monkeypatch.setattr(
        recovery_check, "DEFAULT_PROBES",
        {"dns": _boom, "google": _boom, "bitwarden": _boom, "mattermost": _boom})
    with jobs.use_cron_store(tmp_path / "cron"):
        job = jobs.create_job(prompt="watch", schedule="every 1h", deliver="local")
        claimed = _park_and_claim(job["id"])
        assert jobs.mark_job_run(
            job["id"], False, "Script exited with code 1",
            expected_fire_owner=claimed["fire_claim"]["by"])
        from cron.recovery_check import confirm_catch_up_candidates, maybe_schedule_catch_up_confirm
        maybe_schedule_catch_up_confirm()
        confirm_catch_up_candidates(wait=True)
        assert calls == []
        assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


def _install_agent_run(monkeypatch, home, *, tools: int, error: str | None, cron_failure: bool = False,
                       escape: bool = False):
    from unittest.mock import MagicMock, patch
    from agent import turn_tool_tally

    class FakeAgent:
        session_api_calls = 0

        def __init__(self, *args, **kwargs):
            pass

        def run_conversation(self, *args, **kwargs):
            turn_tool_tally.reset(self)
            for _ in range(tools):
                turn_tool_tally.count_attempt(self)
            if escape:
                raise RuntimeError(error or "Network is unreachable")
            if cron_failure:
                return {"final_response": "[CRON_FAILURE]\nNetwork is unreachable", "failed": False}
            if error:
                return {"final_response": error, "failed": True, "error": error, "completed": False}
            return {"final_response": "ok"}

        def close(self):
            pass

    fake_db = MagicMock()
    fake_db.handle.lineage.tip.side_effect = lambda session_id: session_id
    monkeypatch.setattr(scheduler, "_hermes_home", home)
    monkeypatch.setattr(scheduler, "_sweep_mcp_orphans", lambda: None)
    monkeypatch.setattr("cron.scheduler_authority.job_executes_in_gateway", lambda _job: False)
    patches = [
        patch("cron.scheduler._preflight_job_config", return_value=None),
        patch("persistence_assembly.open_persistence", return_value=fake_db),
        patch("hermes_cli.runtime_provider.resolve_runtime_provider", return_value={
            "api_key": "test-key",
            "base_url": "https://example.invalid/v1",
            "provider": "openrouter",
            "api_mode": "chat_completions",
        }),
        patch("run_agent.AIAgent", FakeAgent),
        patch("cron.scheduler_delivery._resolve_origin", return_value=None),
    ]
    return patches


def _run_claimed_agent_job(job_id, patches):
    from contextlib import ExitStack
    claimed = jobs.get_job(job_id)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        assert scheduler.run_one_job(claimed) is True


def test_text_matched_network_failure_after_a_tool_call_is_not_marked(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    patches = _install_agent_run(
        monkeypatch, home, tools=1, error="Network is unreachable")
    _run_claimed_agent_job(claimed["id"], patches)
    after = jobs.get_job(job["id"])
    assert after["last_status"] == "error"
    assert after["state"] != "paused"
    assert pending_catch_up_slots(after) == []


def test_text_matched_network_failure_with_zero_tools_is_marked(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    patches = _install_agent_run(
        monkeypatch, home, tools=0, error="Network is unreachable")
    _run_claimed_agent_job(claimed["id"], patches)
    assert pending_catch_up_slots(jobs.get_job(job["id"]))

    opaque = jobs.create_job(prompt="opaque", schedule="every 1h", deliver="local")
    claimed_opaque = _park_and_claim(opaque["id"])
    monkeypatch.setattr(recovery_check, "DEFAULT_PROBES", _probe_table(False))
    patches = _install_agent_run(
        monkeypatch, home, tools=0, error="update stopped")
    _run_claimed_agent_job(claimed_opaque["id"], patches)
    _confirm(_probe_table(False))
    assert pending_catch_up_slots(jobs.get_job(opaque["id"]))


def test_cron_failure_marker_after_a_tool_call_is_not_marked(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    patches = _install_agent_run(
        monkeypatch, home, tools=1, error=None, cron_failure=True)
    _run_claimed_agent_job(claimed["id"], patches)
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


def test_escaped_exception_after_a_tool_call_is_not_marked(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    patches = _install_agent_run(
        monkeypatch, home, tools=1, error="Network is unreachable", escape=True)
    _run_claimed_agent_job(claimed["id"], patches)
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


def test_escaped_exception_with_zero_tools_is_marked(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    patches = _install_agent_run(
        monkeypatch, home, tools=0, error="Network is unreachable", escape=True)
    _run_claimed_agent_job(claimed["id"], patches)
    assert pending_catch_up_slots(jobs.get_job(job["id"]))


def test_blocked_recovery_rerun_drops_the_mark_and_stays_scheduled(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    slot = claimed["_scheduled_instant"]
    patches = _install_agent_run(
        monkeypatch, home, tools=0, error="Network is unreachable")
    _run_claimed_agent_job(claimed["id"], patches)
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == [slot]

    recovered = jobs.claim_job_for_fire(job["id"], return_job=True, catch_up_slot=slot)
    assert isinstance(recovered, dict)
    patches = _install_agent_run(
        monkeypatch, home, tools=1, error="Network is unreachable")
    _run_claimed_agent_job(recovered["id"], patches)
    after = jobs.get_job(job["id"])
    assert after["state"] != "paused"
    assert pending_catch_up_slots(after) == []


def _install_gateway_agent_run(monkeypatch, home, *, tools: int, error: str | None, prompts=None):
    """Drive the owner handoff the way admission does: freeze the stored job, then copy flags back."""
    import json
    from tests.cron.conftest import owner_execution_runner
    from agent import turn_tool_tally

    class FakeAgent:
        session_api_calls = 0
        api_mode = "chat_completions"

        def __init__(self, *args, **kwargs):
            pass

        def run_conversation(self, prompt, *args, **kwargs):
            if prompts is not None:
                prompts.append(prompt)
            turn_tool_tally.reset(self)
            for _ in range(tools):
                turn_tool_tally.count_attempt(self)
            if error:
                return {"final_response": error, "failed": True, "error": error, "completed": False}
            return {"final_response": "ok"}

        def close(self):
            pass

    run_owner = owner_execution_runner()

    def canonical(job, **kwargs):
        frozen = json.loads(json.dumps(jobs.get_job(job["id"])))
        result = run_owner(frozen, **kwargs)
        for key in ("_cron_tool_calls_attempted", "_cron_failed_before_agent"):
            job.pop(key, None)
            if key in frozen:
                job[key] = frozen[key]
        return result

    monkeypatch.setattr(scheduler, "_hermes_home", home)
    monkeypatch.setattr(scheduler, "_sweep_mcp_orphans", lambda: None)
    monkeypatch.setattr("cron.scheduler_authority.run_canonical_job", canonical)
    monkeypatch.setattr("cron.scheduler._preflight_job_config", lambda *a, **k: None)
    monkeypatch.setattr("hermes_cli.runtime_provider.resolve_runtime_provider", lambda *a, **k: {
        "api_key": "test-key",
        "base_url": "https://example.invalid/v1",
        "provider": "openrouter",
        "api_mode": "chat_completions",
    })
    monkeypatch.setattr("run_agent.AIAgent", FakeAgent)
    monkeypatch.setattr("cron.scheduler_delivery._resolve_origin", lambda *a, **k: None)


def test_run_job_flags_keep_a_genuine_zero_and_drop_an_invalid_tally():
    from gateway.session_cron import validated_run_job_flags

    assert validated_run_job_flags({"_cron_tool_calls_attempted": 0}) == {
        "_cron_tool_calls_attempted": 0}
    assert validated_run_job_flags({"_cron_tool_calls_attempted": "0"}) == {}
    assert validated_run_job_flags({"_cron_failed_before_agent": True}) == {
        "_cron_failed_before_agent": True}
    assert validated_run_job_flags({"_cron_failed_before_agent": 1}) == {}


def test_gateway_handoff_marks_a_zero_tool_failure(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    _install_gateway_agent_run(monkeypatch, home, tools=0, error="Network is unreachable")
    assert scheduler.run_one_job(claimed) is True
    assert pending_catch_up_slots(jobs.get_job(job["id"]))


def test_gateway_handoff_does_not_mark_after_a_tool_call(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    _install_gateway_agent_run(monkeypatch, home, tools=1, error="Network is unreachable")
    assert scheduler.run_one_job(claimed) is True
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == []


def test_gateway_handoff_gives_an_agent_recovery_run_its_slot(home, monkeypatch):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    slot = claimed["_scheduled_instant"]
    _install_gateway_agent_run(monkeypatch, home, tools=0, error="Network is unreachable")
    assert scheduler.run_one_job(claimed) is True
    assert pending_catch_up_slots(jobs.get_job(job["id"])) == [slot]

    recovered = jobs.claim_job_for_fire(job["id"], return_job=True, catch_up_slot=slot)
    prompts = []
    _install_gateway_agent_run(monkeypatch, home, tools=0, error=None, prompts=prompts)
    assert scheduler.run_one_job(recovered) is True
    assert prompts and slot in prompts[0]
    assert "[SCHEDULED SLOT:" in prompts[0]


def test_unknown_agent_tool_tally_is_not_marked(home):
    job = jobs.create_job(prompt="brief", schedule="every 1h", deliver="local")
    claimed = _park_and_claim(job["id"])
    assert jobs.mark_job_run(
        job["id"], False, "Network is unreachable",
        expected_fire_owner=claimed["fire_claim"]["by"])
    after = jobs.get_job(job["id"])
    assert after["state"] != "paused"
    assert pending_catch_up_slots(after) == []


def test_due_recovery_job_yields_to_the_next_pending_job(home, monkeypatch):
    due = jobs.create_job(prompt="due", schedule="every 1h", deliver="local")
    waiting = jobs.create_job(prompt="waiting", schedule="every 1h", deliver="local")
    now = jobs._hermes_now()
    for job, slot, marked in (
        (due, "2026-12-27T09:00:00+00:00", (now - timedelta(hours=2)).isoformat()),
        (waiting, "2026-12-27T10:00:00+00:00", (now - timedelta(hours=1)).isoformat()),
    ):
        stored = jobs.get_job(job["id"])
        mark_pending_catch_up(stored, slot, error="dns")
        stored["pending_catch_up"]["marked_at"] = marked
        stored["pending_catch_up"]["next_attempt_at"] = marked
        jobs.update_job(job["id"], {"pending_catch_up": stored["pending_catch_up"]})
    parked = (jobs._hermes_now() - timedelta(seconds=5)).isoformat()
    stored = jobs.load_jobs()
    next(row for row in stored if row["id"] == due["id"])["next_run_at"] = parked
    next(row for row in stored if row["id"] == waiting["id"])["next_run_at"] = (
        jobs._hermes_now() + timedelta(hours=1)).isoformat()
    jobs.save_jobs(stored)

    monkeypatch.setattr(scheduler, "_hermes_home", home)
    monkeypatch.setattr(scheduler, "_sweep_mcp_orphans", lambda: None)
    monkeypatch.setattr(recovery_check, "probes_pass", lambda *_a, **_k: True)
    recovered = []

    def _submit(job, pool, process):
        fut = concurrent.futures.Future()
        fut.set_result(True)
        if job.get("_catch_up_slot"):
            recovered.append(job["id"])
        return fut

    monkeypatch.setattr(scheduler, "_submit_with_guard", _submit)
    scheduler._running_job_ids.clear()
    scheduler.tick(verbose=False, headless=False)
    assert recovered == [waiting["id"]]
    due_pending = jobs.get_job(due["id"]).get("pending_catch_up")
    assert isinstance(due_pending, dict)
    assert int(due_pending.get("attempts") or 0) == 0
