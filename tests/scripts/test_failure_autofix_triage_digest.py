"""Warning-only triage_failed batches go to digest_only instead of paging."""

from __future__ import annotations

import sys
import types
from pathlib import Path

from scripts.failure_autofix_page import demote_warning_only_triage_failure

WARNING_PACKETIZER = {
    "source": "PD One Automation Supervisor Packetizer",
    "event_type": "pd-one.incident",
    "condition_key": "pd-one-supervisor-audit:packetizer",
    "summary": "pd one deterministic supervisor audit found new actionable evidence",
    "findings": [
        {
            "severity": "warning",
            "scope": "pdone",
            "automation": "wrapper-x",
            "message": "missing guarded-triage marker in script-y",
        },
        {
            "severity": "warning",
            "scope": "pdone",
            "automation": "wrapper-z",
            "message": "advisory marker missing",
        },
    ],
}
CRITICAL_PACKETIZER = {
    **WARNING_PACKETIZER,
    "findings": [
        {
            "severity": "critical",
            "scope": "pdone",
            "automation": "7a1111111111",
            "message": "cron job failed",
        },
        *WARNING_PACKETIZER["findings"],
    ],
}


def test_warning_only_triage_failed_demotes_to_digest():
    outcome = {
        "outcome": "triage_failed",
        "notify": True,
        "reason": "thin LLM returned unparseable output",
    }
    demoted = demote_warning_only_triage_failure(WARNING_PACKETIZER, outcome)
    assert demoted["outcome"] == "digest_only"
    assert demoted["notify"] is False
    assert outcome["notify"] is True


def test_critical_triage_failed_keeps_paging():
    outcome = {
        "outcome": "triage_failed",
        "notify": True,
        "reason": "thin LLM returned unparseable output",
    }
    kept = demote_warning_only_triage_failure(CRITICAL_PACKETIZER, outcome)
    assert kept["outcome"] == "triage_failed"
    assert kept["notify"] is True


def test_successful_triage_is_unchanged_on_warning_only_batch():
    outcome = {
        "outcome": "needs_input",
        "notify": True,
        "reason": "credentials missing",
    }
    kept = demote_warning_only_triage_failure(
        WARNING_PACKETIZER,
        outcome,
        parsed={"outcome": "triage_failed"},
        first_outcome="needs_input",
    )
    assert kept["outcome"] == "needs_input"
    assert kept["notify"] is True


def test_parse_failure_on_latched_warning_only_batch_goes_to_digest():
    assembled = {
        "outcome": "unresolvable",
        "notify": True,
        "reason": "suppressed_warning_only",
    }
    demoted = demote_warning_only_triage_failure(
        WARNING_PACKETIZER,
        assembled,
        parsed={"outcome": "triage_failed", "notify": True},
        first_outcome="unresolvable",
    )
    assert demoted["outcome"] == "digest_only"
    assert demoted["notify"] is False


def _stub_first_pass(monkeypatch, tmp_path: Path):
    gate = types.ModuleType("failure_autofix_admission_gate")
    allow = types.ModuleType("failure_autofix_allowlist")
    thin = types.ModuleType("failure_autofix_thin_llm")

    class _Decision:
        reason = "admit"
        signature = "packetizer"
        invoke_agent = True

        def as_dict(self):
            return {
                "reason": self.reason,
                "signature": self.signature,
                "invoke_agent": True,
            }

    recorded: list[tuple] = []
    gate.cheap_reject = lambda alert, now=None: None
    gate.decide = lambda alert, now=None, force=False: _Decision()
    gate.record_verdict = lambda *args, **kwargs: recorded.append((args, kwargs))
    gate.should_page_recurrence = lambda alert, now=None: True
    allow.try_allowlist_repair = lambda alert, force=False: {
        "status": "no_match",
        "ok": False,
        "offer": "",
    }
    thin.run_thin_llm = lambda alert, allowlist_result=None: {}
    monkeypatch.setitem(sys.modules, "failure_autofix_admission_gate", gate)
    monkeypatch.setitem(sys.modules, "failure_autofix_allowlist", allow)
    monkeypatch.setitem(sys.modules, "failure_autofix_thin_llm", thin)
    for mod in ("scripts.failure_autofix_first_pass", "scripts.failure_autofix_page"):
        sys.modules.pop(mod, None)

    from scripts import failure_autofix_first_pass as first_pass

    first_pass.RECEIPT_PATH = tmp_path / "first_pass.jsonl"
    first_pass.NOTIFICATION_ROUTER = tmp_path / "missing-router.py"
    first_pass.NOTIFICATION_ROUTER_PYTHON = str(tmp_path / "missing-python")
    pages: list[str] = []

    def _capture_page(alert, markdown):
        pages.append(markdown)
        return {"status": "ok"}

    first_pass._maybe_page = _capture_page
    return first_pass, pages, recorded, allow


def test_first_pass_warning_only_triage_failed_does_not_page(tmp_path: Path, monkeypatch):
    first_pass, pages, recorded, allow = _stub_first_pass(monkeypatch, tmp_path)

    def fake_thin(alert, allowlist_result=None):
        return {
            "outcome": "triage_failed",
            "reason": "thin LLM returned unparseable output",
            "offer": "Inspect failure-autofix thin-LLM receipt",
            "notify": True,
            "ok": False,
        }

    result = first_pass.run_first_pass(
        dict(WARNING_PACKETIZER),
        now=1_700_000_000.0,
        allowlist_fn=allow.try_allowlist_repair,
        thin_llm_fn=fake_thin,
    )
    assert result["outcome"] == "digest_only"
    assert result["notify"] is False
    assert pages == []
    assert recorded
    assert recorded[0][0][1] == "triage_failed"


def test_first_pass_critical_triage_failed_still_pages(tmp_path: Path, monkeypatch):
    first_pass, pages, _recorded, allow = _stub_first_pass(monkeypatch, tmp_path)

    def fake_thin(alert, allowlist_result=None):
        return {
            "outcome": "triage_failed",
            "reason": "thin LLM returned unparseable output",
            "offer": "Inspect failure-autofix thin-LLM receipt",
            "notify": True,
            "ok": False,
        }

    result = first_pass.run_first_pass(
        dict(CRITICAL_PACKETIZER),
        now=1_700_000_000.0,
        allowlist_fn=allow.try_allowlist_repair,
        thin_llm_fn=fake_thin,
    )
    assert result["outcome"] == "triage_failed"
    assert result["notify"] is True
    assert pages
    assert "Failure autofix needs a human decision" in pages[0]


def test_first_pass_successful_triage_still_pages(tmp_path: Path, monkeypatch):
    first_pass, pages, _recorded, allow = _stub_first_pass(monkeypatch, tmp_path)

    def fake_thin(alert, allowlist_result=None):
        return {
            "outcome": "needs_input",
            "reason": "credentials missing",
            "offer": "Rotate credential X",
            "notify": True,
            "ok": False,
        }

    result = first_pass.run_first_pass(
        dict(WARNING_PACKETIZER),
        now=1_700_000_000.0,
        allowlist_fn=allow.try_allowlist_repair,
        thin_llm_fn=fake_thin,
    )
    assert result["outcome"] == "needs_input"
    assert result["notify"] is True
    assert pages
