"""Rare cron jobs warn when they cross ``max_tokens`` instead of hard-stopping.

A schedule that fires fewer than twice in any 24h window (or an explicit
``max_tokens_mode: warn``) finishes the run: ``last_status`` stays ``ok``,
``failure_streak`` stays 0, and ``last_token_budget_warning`` records ``at``,
``used`` and ``budget``. Nothing is appended to the response — the nemo tripwire
owns the PD Error channel. Frequent jobs, an unparseable schedule, and an
explicit ``stop`` keep ``token_budget_exceeded``.
"""

from __future__ import annotations

import copy
import logging
from types import SimpleNamespace

import pytest

from agent.turn_iteration_prep import _apply_cron_token_budget, cron_token_budget_exhausted
from cron.jobs import create_job, get_job, update_job
from cron.jobs_time import fires_per_24h, resolve_max_tokens_mode
from cron.scheduler_bookkeeping import (
    arm_cron_token_budget, finish_completed_run, note_token_budget_stop,
)

_USED = 2_100
_BUDGET = 1_000


@pytest.fixture()
def tmp_cron_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    return tmp_path


def _create(**kwargs):
    kwargs.setdefault("prompt", "say hi")
    return create_job(**kwargs)


def _finish_over(job, monkeypatch, *, used=_USED):
    """Arm, note, and book one successful run whose billed total is over the cap."""
    import cron.scheduler as sched

    monkeypatch.setattr(sched, "finish_execution", lambda *_a, **_k: {"status": "completed"})
    update_job(job["id"], {"failure_streak": 4})
    agent = SimpleNamespace(session_total_tokens=used)
    arm_cron_token_budget(agent, job)
    final = note_token_budget_stop(job, {"total_tokens": used}, "weekly brief")
    delivery = sched._RunDelivery(job=job, success=True, error=None, should_deliver=False)
    assert finish_completed_run(delivery, None, "exec-rare-warn")
    return get_job(job["id"]), final, agent


class TestFiresPer24h:
    def test_cron_weekday_morning_is_one_per_day(self):
        assert fires_per_24h({"kind": "cron", "expr": "15 6 * * 1-5"}) == 1

    def test_cron_every_half_hour_is_forty_eight(self):
        assert fires_per_24h({"kind": "cron", "expr": "*/30 * * * *"}) == 48

    def test_cron_twice_a_day_is_the_warn_boundary(self):
        assert fires_per_24h({"kind": "cron", "expr": "0 0,12 * * *"}) == 2

    def test_interval_is_1440_over_minutes(self):
        assert fires_per_24h({"kind": "interval", "minutes": 1440}) == 1440 / 1440
        assert fires_per_24h({"kind": "interval", "minutes": 720}) == 1440 / 720

    def test_one_shot_is_one_even_when_run_at_is_junk(self):
        assert fires_per_24h({"kind": "once"}) == 1
        assert fires_per_24h({"kind": "once", "run_at": "not-a-date"}) == 1

    @pytest.mark.parametrize("schedule", [
        None,
        "15 6 * * 1-5",
        {"kind": "cron", "expr": "not a cron"},
        {"kind": "cron"},
        {"kind": "interval"},
        {"kind": "interval", "minutes": 0},
        {"kind": "interval", "minutes": -5},
        {"kind": "interval", "minutes": True},
        {"kind": "nope"},
    ])
    def test_unparseable_schedule_is_none(self, schedule):
        assert fires_per_24h(schedule) is None


class TestResolveMode:
    def test_auto_warns_under_two_fires_and_stops_otherwise(self):
        rare = {"schedule": {"kind": "cron", "expr": "15 6 * * 1-5"}}
        frequent = {"schedule": {"kind": "cron", "expr": "*/30 * * * *"}}
        broken = {"schedule": {"kind": "cron", "expr": "not a cron"}}
        assert resolve_max_tokens_mode(rare) == "warn"
        assert resolve_max_tokens_mode(frequent) == "stop"
        assert resolve_max_tokens_mode(broken) == "stop"
        assert resolve_max_tokens_mode({}) == "stop"

    def test_explicit_mode_wins_over_cadence(self):
        rare = {
            "schedule": {"kind": "interval", "minutes": 1440},
            "max_tokens_mode": "stop",
        }
        frequent = {
            "schedule": {"kind": "interval", "minutes": 720},
            "max_tokens_mode": "WARN",
        }
        assert resolve_max_tokens_mode(rare) == "stop"
        assert resolve_max_tokens_mode(frequent) == "warn"


class TestWarnModeRun:
    @pytest.mark.parametrize("schedule,kind_check", [
        ("15 6 * * 1-5", lambda schedule: schedule["kind"] == "cron" and schedule["expr"] == "15 6 * * 1-5"),
        ("1d", lambda schedule: schedule["kind"] == "interval" and schedule["minutes"] == 1440),
        ("in 2h", lambda schedule: schedule["kind"] == "once"),
    ])
    def test_rare_schedule_records_a_warning_and_stays_ok(self, tmp_cron_dir, monkeypatch, caplog, schedule, kind_check):
        job = _create(schedule=schedule, max_tokens=_BUDGET)
        assert kind_check(job["schedule"])
        assert fires_per_24h(job["schedule"]) < 2
        with caplog.at_level(logging.WARNING, logger="cron.scheduler_bookkeeping"):
            stored, final, agent = _finish_over(job, monkeypatch)

        assert final == "weekly brief"
        assert "[token budget]" not in final
        assert "_cron_max_tokens" not in agent.__dict__
        assert cron_token_budget_exhausted(agent) is False
        assert _apply_cron_token_budget(agent, "weekly brief") is None
        assert stored["last_status"] == "ok"
        assert stored["failure_streak"] == 0
        assert stored["last_error"] is None
        assert stored.get("last_failure") is None
        assert stored["last_token_budget_warning"] == {
            "at": stored["last_run_at"], "used": _USED, "budget": _BUDGET,
        }
        assert any("not stopped" in record.message for record in caplog.records)
        if job["schedule"]["kind"] != "once":
            assert stored["enabled"] is True
            assert stored["state"] == "scheduled"

    def test_explicit_warn_on_a_frequent_job_also_finishes(self, tmp_cron_dir, monkeypatch):
        job = _create(schedule="*/30 * * * *", max_tokens=_BUDGET)
        job = copy.deepcopy(job)
        job["max_tokens_mode"] = "warn"
        stored, final, agent = _finish_over(job, monkeypatch)
        assert "_cron_max_tokens" not in agent.__dict__
        assert final == "weekly brief"
        assert stored["last_status"] == "ok"
        assert stored["failure_streak"] == 0
        assert stored["last_token_budget_warning"]["used"] == _USED


class TestStopModeUnchanged:
    @pytest.mark.parametrize("schedule,minutes", [
        ("*/30 * * * *", None),
        ("12h", 720),
    ])
    def test_frequent_schedule_still_stops(self, tmp_cron_dir, monkeypatch, schedule, minutes):
        job = _create(schedule=schedule, max_tokens=_BUDGET)
        if minutes is None:
            assert job["schedule"]["expr"] == "*/30 * * * *"
        else:
            assert job["schedule"]["minutes"] == minutes
        assert fires_per_24h(job["schedule"]) >= 2
        stored, final, agent = _finish_over(job, monkeypatch)
        assert agent._cron_max_tokens == _BUDGET
        assert cron_token_budget_exhausted(agent) is True
        assert "[token budget]" in final
        assert "2,100" in final and "1,000" in final
        assert stored["last_status"] == "token_budget_exceeded"
        assert stored["failure_streak"] == 0
        assert "2,100" in stored["last_error"]
        assert "last_token_budget_warning" not in stored

    def test_unparseable_schedule_still_stops(self, tmp_cron_dir, monkeypatch):
        job = copy.deepcopy(_create(schedule="1d", max_tokens=_BUDGET))
        job["schedule"] = {"kind": "cron", "expr": "not a cron"}
        assert fires_per_24h(job["schedule"]) is None
        stored, final, agent = _finish_over(job, monkeypatch)
        assert agent._cron_max_tokens == _BUDGET
        assert stored["last_status"] == "token_budget_exceeded"
        assert "[token budget]" in final
        assert stored["failure_streak"] == 0
        assert "last_token_budget_warning" not in stored

    def test_explicit_stop_on_a_rare_job_still_stops(self, tmp_cron_dir, monkeypatch):
        job = copy.deepcopy(_create(schedule="15 6 * * 1-5", max_tokens=_BUDGET))
        job["max_tokens_mode"] = "stop"
        assert fires_per_24h(job["schedule"]) < 2
        stored, final, agent = _finish_over(job, monkeypatch)
        assert agent._cron_max_tokens == _BUDGET
        assert stored["last_status"] == "token_budget_exceeded"
        assert stored["failure_streak"] == 0
        assert "[token budget]" in final
        assert "last_token_budget_warning" not in stored
