"""Catch-up for cron jobs that fail while an outside dependency is down.

Pure-data contracts: injected clocks and probes, no network. Covers the
classifier, the three ``catch_up`` policies, recovery gating, one-at-a-time
dispatch, ledger dedupe, slot-key passing, and the rare-job never-pause rule.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from cron import jobs
from cron.dependency_outage import (
    catch_up_policy,
    is_transient_dependency_failure,
    mark_pending_catch_up,
    rare_job_must_not_pause,
    settle_pending_catch_up,
)
from cron.occurrences import pending_catch_up_slots, slot_env_for_job
from cron.recovery_check import _probe_bitwarden, run_recovery_check


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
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
    from cron.executions import create_execution, finish_execution, mark_execution_running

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
    monkeypatch.setattr(
        "agent.secret_sources.bitwarden.find_bws", lambda **_kw: None)

    def _no_connect(*_a, **_k):
        raise AssertionError("Bitwarden probe opened a socket with no bws install")

    monkeypatch.setattr("socket.create_connection", _no_connect)
    assert _probe_bitwarden() is True


def test_rare_job_is_never_paused_after_an_outage_failure(home):
    job = jobs.create_job(prompt="daily", schedule="0 9 * * *", deliver="local")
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
