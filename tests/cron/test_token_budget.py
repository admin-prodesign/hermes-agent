"""Per-job ``max_tokens``: store, CLI surface, and the cron run that records the stop.

Absent means unlimited, including a jobs.json written before the field existed.
A run that reaches the cap stays a successful delivery (schedule advances, no failure
streak) and keeps the reason on ``last_error``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent.turn_iteration_prep import cron_token_budget_note
from cron.job_definition import merge_job_definition
from cron.jobs import create_job, get_job, load_jobs, mark_job_run, update_job
from cron.scheduler_bookkeeping import finish_completed_run, note_token_budget_stop


@pytest.fixture()
def tmp_cron_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    return tmp_path


def _create(**kwargs):
    kwargs.setdefault("prompt", "say hi")
    kwargs.setdefault("schedule", "every 1h")
    return create_job(**kwargs)


class TestJobStore:
    def test_round_trip_with_and_without_the_field(self, tmp_cron_dir):
        from cron.jobs import JOBS_FILE

        uncapped = _create()
        raw = JOBS_FILE.read_text(encoding="utf-8")
        assert "max_tokens" not in json.loads(raw)["jobs"][0]
        assert load_jobs()[0].get("max_tokens") is None
        # Loading an older store must not rewrite it to add the key.
        assert JOBS_FILE.read_text(encoding="utf-8") == raw

        capped = _create(max_tokens=2_000_000)
        assert load_jobs()[1]["max_tokens"] == 2_000_000
        assert get_job(capped["id"])["max_tokens"] == 2_000_000

        # A hand-edited store that never had the field still loads, and stays without it.
        payload = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
        payload["jobs"] = [j for j in payload["jobs"] if j["id"] == uncapped["id"]]
        assert "max_tokens" not in payload["jobs"][0]
        before = json.dumps(payload)
        JOBS_FILE.write_text(before, encoding="utf-8")
        loaded = load_jobs()
        assert len(loaded) == 1 and "max_tokens" not in loaded[0]
        assert "max_tokens" not in JOBS_FILE.read_text(encoding="utf-8")

    def test_edit_clears_with_zero_or_blank_and_keeps_the_key_otherwise(self, tmp_cron_dir):
        job = _create(max_tokens="2000000")
        assert job["max_tokens"] == 2_000_000
        assert update_job(job["id"], {"name": "renamed"})["max_tokens"] == 2_000_000

        assert "max_tokens" not in update_job(job["id"], {"max_tokens": 0})
        assert "max_tokens" not in load_jobs()[0]
        update_job(job["id"], {"max_tokens": 500})
        assert "max_tokens" not in update_job(job["id"], {"max_tokens": ""})
        assert "max_tokens" not in get_job(job["id"])

    @pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "lots"])
    def test_create_rejects_a_non_positive_budget_and_persists_nothing(self, tmp_cron_dir, bad):
        with pytest.raises(ValueError):
            _create(max_tokens=bad)
        assert load_jobs() == []

    def test_update_rejects_a_negative_budget_without_clearing_the_stored_one(self, tmp_cron_dir):
        job = _create(max_tokens=100)
        with pytest.raises(ValueError):
            update_job(job["id"], {"max_tokens": -3})
        assert get_job(job["id"])["max_tokens"] == 100

    def test_budget_stop_keeps_the_reason_and_does_not_count_as_a_failure(self, tmp_cron_dir):
        job = _create(max_tokens=2_000_000)
        note = cron_token_budget_note(2_100_000, 2_000_000)
        assert mark_job_run(job["id"], success=True, error=note, status="token_budget_exceeded")
        stored = get_job(job["id"])
        assert stored["last_status"] == "token_budget_exceeded"
        assert "2,100,000" in stored["last_error"]
        assert "2,000,000" in stored["last_error"]
        assert stored["failure_streak"] == 0
        assert stored.get("last_failure") is None
        assert stored["state"] == "scheduled"
        assert stored["enabled"] is True

    def test_distribution_merge_keeps_and_can_drop_the_cap(self):
        schedule = {"kind": "interval", "minutes": 60, "display": "every 1h"}
        local = {
            "id": "j", "schedule": schedule, "max_tokens": 100,
            "repeat": {"completed": 2, "times": None}, "state": "paused", "enabled": False,
        }
        merged = merge_job_definition(local, {
            "schedule": schedule, "max_tokens": 2_000_000, "repeat": {"times": None},
        })
        assert merged["max_tokens"] == 2_000_000
        dropped = merge_job_definition(local, {"schedule": schedule, "repeat": {"times": None}})
        assert "max_tokens" not in dropped


def test_list_and_doctor_show_the_cap_without_calling_it_a_failure():
    from hermes_cli.cron import _cron_doctor_issues_for_job, _job_rows, _last_run_display, _run_outcome

    rows = dict(_job_rows({
        "name": "brief", "schedule_display": "every 1h", "repeat": {}, "deliver": "local",
        "max_tokens": 2_000_000, "enabled": False, "state": "paused",
    }))
    assert rows["Token budget"] == "2,000,000 tokens per run"
    uncapped = dict(_job_rows({
        "name": "brief", "schedule_display": "every 1h", "repeat": {}, "deliver": "local",
        "enabled": False, "state": "paused",
    }))
    assert "Token budget" not in uncapped

    shown = _last_run_display({
        "last_status": "token_budget_exceeded",
        "last_error": cron_token_budget_note(2_100_000, 2_000_000),
        "failure_streak": 0,
    })
    assert "stopped at token budget" in shown
    assert "2,100,000" in shown

    issues = _cron_doctor_issues_for_job({
        "last_status": "token_budget_exceeded",
        "last_error": "used 2,100,000 of budget 2,000,000",
        "enabled": False, "state": "paused",
    })
    assert not any("last run failed" in issue for issue in issues)

    outcome = _run_outcome({
        "executed": True, "execution_success": True,
        "last_status": "token_budget_exceeded",
        "last_error": cron_token_budget_note(2_100_000, 2_000_000),
    })
    assert "stopped at the token budget" in outcome
    assert "output was delivered" in outcome


def test_finish_completed_run_records_the_stop_even_when_delivery_was_queued(tmp_cron_dir, monkeypatch):
    import cron.scheduler as sched

    monkeypatch.setattr(sched, "finish_execution", lambda *_a, **_k: {"status": "completed"})
    job = _create(max_tokens=2_000_000)
    note = cron_token_budget_note(2_100_000, 2_000_000)
    run = dict(get_job(job["id"]), _token_budget_stop=note, last_delivery_queued={"execution_id": "x"})
    delivery = sched._RunDelivery(job=run, success=True, error=None, should_deliver=True)
    assert finish_completed_run(delivery, None, "exec-budget")
    stored = get_job(job["id"])
    assert stored["last_status"] == "token_budget_exceeded"
    assert stored["last_error"] == note
    assert stored["failure_streak"] == 0
    assert stored.get("last_failure") is None


def test_note_appends_when_the_final_answer_itself_overshoots_and_not_when_under():
    job = {"max_tokens": 2_000_000}
    noted = note_token_budget_stop(job, {"total_tokens": 2_100_000}, "weekly brief")
    assert noted.startswith("weekly brief")
    assert "[token budget]" in noted
    assert job["_token_budget_stop"] in noted

    again = {}
    same = note_token_budget_stop(again, {"total_tokens": 10}, "weekly brief")
    assert same == "weekly brief"
    assert "_token_budget_stop" not in again

    uncapped = {}
    assert note_token_budget_stop(uncapped, {"total_tokens": 9_000_000}, "weekly brief") == "weekly brief"


def _run_owned(job, tmp_path: Path, result: dict):
    """Drive the real ``run_job`` through the owner bridge with a scripted agent result."""
    from gateway.session_contract import SessionRef
    from gateway.session_cron import current_execution, execute
    from tests.fixtures.storage_seed import seed_session
    from tests.gateway.fixtures.storage_handles import storage_handle

    (tmp_path / "config.yaml").write_text("model:\n  default: test-model\n  provider: openrouter\n")
    ref = SessionRef("test-profile", "cron-owner-session")
    admission_id = "cron-owner-admission"
    store = storage_handle(tmp_path)
    seed_session(store, ref.session_id, "cron")
    authority = SimpleNamespace(
        persistence=store,
        sessions={ref.session_id: SimpleNamespace(source=SimpleNamespace(user_id="cron-owner"))},
        pending_results={},
    )
    row = {
        "admission_id": admission_id, "request_id": "cron-owner-request",
        "principal_id": "cron-owner", "owner_epoch": 1, "generation": 1, "payload": {"text": ""},
    }
    policy = SimpleNamespace(request_json=json.dumps({
        "cron_job": job, "extra_prompt": None, "request_id": "cron-owner-request",
    }))

    def _resolve(**kwargs):
        return {
            "api_key": "test-key", "base_url": "https://example.invalid/v1",
            "provider": "openrouter", "api_mode": "chat_completions",
        }

    async def run():
        previous = current_execution()
        try:
            await execute(authority, ref, row, policy)
        except RuntimeError:
            if admission_id not in authority.pending_results:
                raise
        assert current_execution() is previous
        saved = authority.pending_results[admission_id]["result"]
        job.update(saved.get("cron_job_flags") or {})
        return tuple(saved["cron_result"])

    with patch("cron.scheduler._hermes_home", tmp_path), \
         patch("cron.scheduler._get_hermes_home", return_value=tmp_path), \
         patch("cron.scheduler_delivery._resolve_origin", return_value=None), \
         patch("hermes_cli.env_loader.load_hermes_dotenv"), \
         patch("hermes_cli.env_loader.reset_secret_source_cache"), \
         patch("hermes_cli.runtime_provider.resolve_runtime_provider", side_effect=_resolve), \
         patch("run_agent.AIAgent") as mock_agent_cls:
        mock_agent = MagicMock()
        mock_agent.run_conversation.return_value = result
        mock_agent_cls.return_value = mock_agent
        try:
            outcome = asyncio.run(run())
        finally:
            store.close()
    return outcome, mock_agent


def test_cron_run_halts_at_the_budget_and_still_returns_the_output(tmp_path):
    job = {
        "id": "budget-job", "name": "brief", "prompt": "write the brief",
        "max_tokens": 2_000_000,
    }
    result = {
        "final_response": "weekly brief", "failed": False, "completed": True,
        "total_tokens": 2_100_000, "turn_exit_reason": "text_response(stop)",
    }
    (success, output, final, error), agent = _run_owned(job, tmp_path, result)

    assert success is True, error
    assert "weekly brief" in final
    assert "[token budget]" in final
    assert "2,100,000" in final and "2,000,000" in final
    assert "[token budget]" in output
    assert job["_token_budget_stop"]
    assert agent._cron_max_tokens == 2_000_000


def test_cron_run_without_a_budget_completes_unchanged(tmp_path):
    job = {"id": "open-job", "name": "brief", "prompt": "write the brief"}
    result = {
        "final_response": "weekly brief", "failed": False, "completed": True,
        "total_tokens": 3_200_000, "turn_exit_reason": "text_response(stop)",
    }
    (success, _output, final, error), agent = _run_owned(job, tmp_path, result)

    assert success is True, error
    assert final == "weekly brief"
    assert "[token budget]" not in final
    assert "_token_budget_stop" not in job
    assert "_cron_max_tokens" not in agent.__dict__
