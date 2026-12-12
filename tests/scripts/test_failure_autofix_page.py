"""Needs-decision page: findings, latch times in TPE, and drift checks stay visible."""

from __future__ import annotations

import json
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

from scripts.failure_autofix_page import (
    NOTIFY_REMIND_SECONDS,
    append_admission_decision,
    concrete_decision,
    critical_fingerprint,
    critical_finding_keys,
    evaluate_page_emit,
    latch_times_from_state,
    normalize_condition_key,
    record_notified_critical_fingerprint,
    render_needs_decision_page,
)

SIGNATURE = (
    "automation-self-heal-monitor|automation.condition_finding|other|"
    "pd one automation self-heal monitor found cron/systemd issues"
)
TRIED = datetime(2026, 11, 16, 10, 4, tzinfo=UTC)  # 18:04 TPE
UNTIL = datetime(2026, 11, 17, 10, 4, tzinfo=UTC)  # 18:04 TPE the next day
DEPLOY = {
    "kind": "systemd_user_unit_failed",
    "unit": "hermes-deploy.service",
    "error": "Main process exited, status=1/FAILURE",
    "action": "needs review before reset/restart",
    "since": "2026-11-17T02:14:00+08:00",
    "hit_count": 4,
}
DRIFT = {
    "kind": "systemd_user_unit_failed",
    "unit": "hermes-deploy-drift.service",
    "error": "Main process exited, status=1/FAILURE",
    "action": "needs review before reset/restart",
    "suppress": True,
    "severity": "info",
    "downgrade": True,
}


def _page(alert: dict, **kwargs) -> str:
    text, _decision = render_needs_decision_page(alert, **kwargs)
    return text


def test_findings_replace_the_generic_summary_and_name_the_reset():
    alert = {
        "source": "automation-self-heal-monitor",
        "summary": "PD One automation self-heal monitor found cron/systemd issues",
        "findings": [DEPLOY],
    }
    page = _page(
        alert,
        reason="unresolvable_latched",
        offer="",
        signature=SIGNATURE,
        latch_tried_at=TRIED,
        latch_until=UNTIL,
    )
    assert "`systemd_user_unit_failed` `hermes-deploy.service`" in page
    assert "Main process exited, status=1/FAILURE" in page
    assert "since 2026-11-17 02:14 TPE, 4 hits" in page
    assert "OK to `systemctl --user reset-failed hermes-deploy.service`?" in page
    assert "**Latch:**" not in page
    assert "found cron/systemd issues" not in page
    assert "Do not re-burn LLM" not in page
    assert "Why automation stopped" not in page


def test_summary_and_detail_when_the_event_has_no_findings():
    alert = {
        "source": "automation-self-heal-monitor",
        "summary": "PD One automation self-heal monitor found cron/systemd issues",
        "detail": "Watcher log had no structured rows.",
    }
    page, decision = render_needs_decision_page(
        alert,
        reason="verify_failed",
        offer="Allowlist repair ran but post-verify failed.",
        signature=SIGNATURE,
    )
    assert "**Summary:**" in page
    assert "found cron/systemd issues" in page
    assert "Watcher log had no structured rows." in page
    assert decision == "Allowlist repair ran but post-verify failed."
    assert "**Latch:**" not in page
    assert "**Findings:**" not in page


def test_prose_detail_line_becomes_a_finding_when_findings_is_absent():
    alert = {
        "source": "automation-self-heal-monitor",
        "summary": "PD One automation self-heal monitor found cron/systemd issues",
        "detail": (
            "systemd_user_unit_failed hermes-deploy.service — "
            "Main process exited, status=1/FAILURE. "
            "Action: needs review before reset/restart"
        ),
    }
    page, decision = render_needs_decision_page(
        alert, reason="unresolvable_latched", offer="", signature=SIGNATURE
    )
    assert "`hermes-deploy.service`" in page
    assert "status=1/FAILURE" in page
    assert decision == "OK to `systemctl --user reset-failed hermes-deploy.service`?"
    assert "**Latch:**" not in page


MONITOR_DETAIL = """\
## Automation Self-Heal Report
Checked: 2026-11-17 02:14 TPE
Mode: report
Guardrails: do not reset units from this header

### Needs review / approval
- **systemd_user_unit_failed** `hermes-deploy.service` — ● hermes-deploy.service loaded failed failed Hermes deploy worker (build, wait for idle profiles, cut over); last error: hermes-deploy.service: Main process exited, code=exited, status=1/FAILURE. Action: needs review before reset/restart
- **cron_job_failed** `nightly-sync` — 3 consecutive failures; last EXIT 1 at 2026-11-17T02:14:00+08:00; log /var/log/nightly-sync.log. Action: inspect the log

### Guardrails
- **systemd_user_unit_failed** `guarded.service` — last error: hidden by guardrails. Action: ignore

### Info
- **systemd_user_unit_failed** `quiet-probe.service` — last error: low severity noise. Action: ignore
- **systemd_user_unit_failed** `hermes-deploy-drift.service` — last error: drift while autodeploy is paused. Action: needs review before reset/restart
"""


def test_markdown_report_detail_uses_the_needs_review_line():
    alert = {
        "source": "automation-self-heal-monitor",
        "summary": "PD One automation self-heal monitor found cron/systemd issues",
        "detail": MONITOR_DETAIL,
    }
    page, decision = render_needs_decision_page(
        alert, reason="unresolvable_latched", offer="", signature=SIGNATURE
    )
    assert (
        "`systemd_user_unit_failed` `hermes-deploy.service` — "
        "hermes-deploy.service: Main process exited, code=exited, status=1/FAILURE"
        in page
    )
    assert "loaded failed failed" not in page
    assert (
        "`cron_job_failed` `nightly-sync` — "
        "3 consecutive failures; last EXIT 1 at 2026-11-17T02:14:00+08:00; "
        "log /var/log/nightly-sync.log" in page
    )
    assert decision == "OK to `systemctl --user reset-failed hermes-deploy.service`?"
    assert "hermes-deploy-drift.service" in page
    assert "Automation Self-Heal Report" not in page
    assert "do not reset units from this header" not in page
    assert "guarded.service" not in page
    assert "quiet-probe.service" not in page
    assert "low severity noise" not in page


def test_latched_page_without_findings_uses_plain_repair_decision():
    alert = {"source": "automation-self-heal-monitor", "summary": "latched class"}
    page, decision = render_needs_decision_page(
        alert,
        reason="unresolvable_latched",
        offer="Signature is latched after a prior blocked repair. Do not re-burn LLM.",
        signature=SIGNATURE,
        latch_tried_at=TRIED.timestamp(),
        latch_until=UNTIL.timestamp(),
    )
    assert "clear the latch" not in decision.lower()
    assert "latch" not in decision.lower()
    assert decision in page
    assert "**Latch:**" not in page


def test_extra_findings_are_counted_after_five():
    findings = [
        {
            "kind": "systemd_user_unit_failed",
            "unit": f"unit-{index}.service",
            "error": f"exit {index}",
        }
        for index in range(7)
    ]
    page = _page(
        {"source": "monitor", "findings": findings},
        reason="verify_failed",
        offer="",
        signature="",
    )
    assert "`unit-0.service`" in page
    assert "`unit-4.service`" in page
    assert "`unit-5.service`" not in page
    assert "- +2 more" in page


def test_drift_check_stays_on_the_page_while_autodeploy_is_paused():
    alert = {
        "source": "automation-self-heal-monitor",
        "summary": "PD One automation self-heal monitor found cron/systemd issues",
        "autodeploy_paused": True,
        "suppressed_findings": [DRIFT],
        "downgraded_findings": [DRIFT],
    }
    page, decision = render_needs_decision_page(
        alert, reason="unresolvable_latched", offer="", signature=SIGNATURE
    )
    assert "hermes-deploy-drift.service" in page
    assert "status=1/FAILURE" in page
    assert decision == "OK to inspect `hermes-deploy-drift.service`?"
    assert "info" not in page
    assert "downgrad" not in page


def test_deploy_and_drift_findings_both_show_and_the_decision_is_the_deploy_reset():
    alert = {
        "source": "automation-self-heal-monitor",
        "autodeploy_paused": True,
        "findings": [DRIFT, DEPLOY],
    }
    page, decision = render_needs_decision_page(
        alert, reason="needs_input", offer="", signature=""
    )
    assert "hermes-deploy-drift.service" in page
    assert "hermes-deploy.service" in page
    assert decision == "OK to `systemctl --user reset-failed hermes-deploy.service`?"


def test_pages_redact_tokens_env_values_and_keep_the_unit_error():
    secret = "supersecretvalue"
    bearer = "abc.def.ghi"
    api_key = "sk-live-secret"
    alert = {
        "source": "automation-self-heal-monitor",
        "summary": f"MATTERMOST_TOKEN={secret} failed",
        "detail": f'{{"api_key": "{api_key}"}}',
        "findings": [
            {
                "kind": "systemd_user_unit_failed",
                "unit": "hermes-deploy.service",
                "error": (
                    f"Main process exited, status=1/FAILURE TOKEN={secret} "
                    f'Bearer {bearer} "api_key": "{api_key}"'
                ),
            }
        ],
    }
    page, _decision = render_needs_decision_page(
        alert, reason="needs_input", offer="", signature=""
    )
    assert secret not in page
    assert bearer not in page
    assert api_key not in page
    assert "status=1/FAILURE" in page
    assert "[REDACTED]" in page


def test_error_line_is_truncated_near_two_hundred_characters():
    alert = {
        "source": "monitor",
        "findings": [
            {
                "kind": "systemd_user_unit_failed",
                "unit": "hermes-deploy.service",
                "error": "x" * 240,
            }
        ],
    }
    page = _page(alert, reason="needs_input", offer="", signature="")
    finding = next(line for line in page.splitlines() if line.startswith("- `"))
    shown = finding.split("— ", 1)[1]
    assert len(shown) == 200
    assert shown.endswith("…")


def test_nested_automation_incident_findings_are_used():
    alert = {
        "source": "automation-self-heal-monitor",
        "summary": "generic",
        "automation_incident": {
            "kind": "automation.condition_finding",
            "findings": [DEPLOY],
        },
    }
    decision = concrete_decision(alert, reason="needs_input", offer="", signature="")
    assert "hermes-deploy.service" in decision


def test_latch_times_come_from_the_admission_state(tmp_path: Path):
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "signatures": {
                    SIGNATURE: {
                        "last_verdict_at": TRIED.timestamp(),
                        "unresolvable_until": UNTIL.timestamp(),
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    tried, until = latch_times_from_state(SIGNATURE, path)
    assert tried == TRIED.timestamp()
    assert until == UNTIL.timestamp()
    assert latch_times_from_state("", path) == (None, None)
    assert latch_times_from_state(SIGNATURE, tmp_path / "missing.json") == (None, None)


def test_first_pass_latched_page_includes_the_finding(tmp_path: Path, monkeypatch):
    gate = types.ModuleType("failure_autofix_admission_gate")
    allow = types.ModuleType("failure_autofix_allowlist")
    thin = types.ModuleType("failure_autofix_thin_llm")

    class _Decision:
        reason = "unresolvable_latched"
        signature = SIGNATURE
        invoke_agent = False

        def as_dict(self):
            return {
                "reason": self.reason,
                "signature": self.signature,
                "invoke_agent": False,
            }

    gate.cheap_reject = lambda alert, now=None: _Decision()
    gate.decide = lambda alert, now=None, force=False: _Decision()
    gate.record_verdict = lambda *args, **kwargs: None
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

    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "signatures": {
                    SIGNATURE: {
                        "last_verdict_at": TRIED.timestamp(),
                        "unresolvable_until": UNTIL.timestamp(),
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))

    from scripts import failure_autofix_first_pass as first_pass

    first_pass.RECEIPT_PATH = tmp_path / "first_pass.jsonl"
    first_pass.NOTIFICATION_ROUTER = tmp_path / "missing-router.py"
    first_pass.NOTIFICATION_ROUTER_PYTHON = str(tmp_path / "missing-python")
    result = first_pass.run_first_pass(
        {
            "source": "automation-self-heal-monitor",
            "summary": "PD One automation self-heal monitor found cron/systemd issues",
            "event_type": "pd-one.incident",
            "severity": "error",
            "findings": [DEPLOY],
        },
        now=TRIED.timestamp(),
        allowlist_fn=allow.try_allowlist_repair,
    )
    page = result["notification_markdown"]
    assert "hermes-deploy.service" in page
    assert result["offer"] == (
        "OK to `systemctl --user reset-failed hermes-deploy.service`?"
    )
    assert "Do not re-burn LLM" not in page


PACKETIZER_SIGNATURE = (
    "pd one automation supervisor packetizer|automation.condition_finding|"
    "unsafe|pd-one-supervisor-audit:|pd one deterministic supervisor audit "
    "found new actionable evidence"
)
PACKETIZER_CONDITION_KEY = "pd-one-supervisor-audit:packetizer"
CRITICAL_CRON = {
    "severity": "critical",
    "scope": "pdone",
    "automation": "7a1111111111",
    "message": "cron job failed at 2026-12-01T10:00:00+00:00",
}
CRITICAL_CRON_B = {
    "severity": "critical",
    "scope": "pdone",
    "automation": "7b2222222222",
    "message": "second cron failed",
}
WARNING_MARKER = {
    "severity": "warning",
    "scope": "pdone",
    "automation": "wrapper-x",
    "message": "missing guarded-triage marker in script-y",
}


def _supervisor_alert(findings: list[dict]) -> dict:
    return {
        "source": "PD One Automation Supervisor Packetizer",
        "event_type": "pd-one.incident",
        "condition_key": PACKETIZER_CONDITION_KEY,
        "summary": "pd one deterministic supervisor audit found new actionable evidence",
        "findings": findings,
    }


def test_unchanged_critical_fingerprint_suppresses_page(tmp_path: Path, monkeypatch):
    state = tmp_path / "state.json"
    decisions = tmp_path / "decisions.jsonl"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_DECISIONS", str(decisions))
    alert = _supervisor_alert([CRITICAL_CRON, CRITICAL_CRON_B, WARNING_MARKER])
    fp = critical_fingerprint(alert)
    record_notified_critical_fingerprint(
        PACKETIZER_CONDITION_KEY,
        fp,
        critical_keys=critical_finding_keys(alert),
        state_path=state,
    )
    verdict = evaluate_page_emit(alert, PACKETIZER_SIGNATURE, state_path=state)
    assert not verdict.emit
    assert verdict.reason == "suppressed_unchanged"
    _, decision = render_needs_decision_page(
        alert,
        reason="unresolvable_latched",
        offer="",
        signature=PACKETIZER_SIGNATURE,
    )
    assert "clear the latch" not in decision.lower()


def test_new_critical_lists_only_new_item(tmp_path: Path, monkeypatch):
    state = tmp_path / "state.json"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    base = _supervisor_alert([CRITICAL_CRON, WARNING_MARKER])
    fp = critical_fingerprint(base)
    record_notified_critical_fingerprint(
        PACKETIZER_CONDITION_KEY,
        fp,
        critical_keys=critical_finding_keys(base),
        state_path=state,
    )
    updated = _supervisor_alert([CRITICAL_CRON, CRITICAL_CRON_B, WARNING_MARKER])
    verdict = evaluate_page_emit(updated, PACKETIZER_SIGNATURE, state_path=state)
    assert verdict.emit
    page, decision = render_needs_decision_page(
        updated,
        reason="unresolvable_latched",
        offer="",
        signature=PACKETIZER_SIGNATURE,
        page_change=verdict.change,
    )
    assert "7b2222222222" in page
    assert "7a1111111111" not in page
    assert "Added 1 critical" in page
    assert "clear the latch" not in decision.lower()


def test_removed_critical_is_noted_in_change_section(tmp_path: Path, monkeypatch):
    state = tmp_path / "state.json"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    both = _supervisor_alert([CRITICAL_CRON, CRITICAL_CRON_B])
    record_notified_critical_fingerprint(
        PACKETIZER_CONDITION_KEY,
        critical_fingerprint(both),
        critical_keys=critical_finding_keys(both),
        state_path=state,
    )
    one_left = _supervisor_alert([CRITICAL_CRON])
    verdict = evaluate_page_emit(one_left, PACKETIZER_SIGNATURE, state_path=state)
    assert verdict.emit
    page, _decision = render_needs_decision_page(
        one_left,
        reason="unresolvable_latched",
        offer="",
        signature=PACKETIZER_SIGNATURE,
        page_change=verdict.change,
    )
    assert "Cleared 1 critical" in page


def test_warning_only_change_does_not_emit_page(tmp_path: Path, monkeypatch):
    state = tmp_path / "state.json"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    critical_only = _supervisor_alert([CRITICAL_CRON])
    record_notified_critical_fingerprint(
        PACKETIZER_CONDITION_KEY,
        critical_fingerprint(critical_only),
        critical_keys=critical_finding_keys(critical_only),
        state_path=state,
    )
    extra_warning = _supervisor_alert([CRITICAL_CRON, WARNING_MARKER, WARNING_MARKER | {"automation": "wrapper-z"}])
    verdict = evaluate_page_emit(extra_warning, PACKETIZER_SIGNATURE, state_path=state)
    assert not verdict.emit
    assert verdict.reason == "suppressed_unchanged"


def test_suppressed_unchanged_writes_decisions_jsonl(tmp_path: Path, monkeypatch):
    decisions = tmp_path / "decisions.jsonl"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_DECISIONS", str(decisions))
    append_admission_decision(
        {"ts": 1, "signature": PACKETIZER_SIGNATURE, "decision": "suppressed_unchanged"},
        decisions_path=decisions,
    )
    row = json.loads(decisions.read_text(encoding="utf-8").strip())
    assert row["decision"] == "suppressed_unchanged"


def test_first_occurrence_notifies(tmp_path: Path, monkeypatch):
    state = tmp_path / "state.json"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    alert = _supervisor_alert([CRITICAL_CRON])
    verdict = evaluate_page_emit(
        alert, PACKETIZER_SIGNATURE, state_path=state, now=1_000_000.0
    )
    assert verdict.emit
    assert verdict.reason == "critical_changed"


def test_identical_repeat_suppressed_even_when_signature_differs(
    tmp_path: Path, monkeypatch
):
    state = tmp_path / "state.json"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    alert = _supervisor_alert([CRITICAL_CRON])
    fp = critical_fingerprint(alert)
    record_notified_critical_fingerprint(
        PACKETIZER_CONDITION_KEY,
        fp,
        critical_keys=critical_finding_keys(alert),
        state_path=state,
        now=1_000_000.0,
    )
    other_signature = PACKETIZER_SIGNATURE + "|tick-2"
    verdict = evaluate_page_emit(
        alert, other_signature, state_path=state, now=1_000_100.0
    )
    assert not verdict.emit
    assert verdict.reason == "suppressed_unchanged"


def test_unchanged_fingerprint_waits_seven_days_not_24h(
    tmp_path: Path, monkeypatch
):
    state = tmp_path / "state.json"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    alert = _supervisor_alert([CRITICAL_CRON])
    fp = critical_fingerprint(alert)
    base = 1_700_000_000.0
    record_notified_critical_fingerprint(
        PACKETIZER_CONDITION_KEY,
        fp,
        critical_keys=critical_finding_keys(alert),
        state_path=state,
        now=base,
    )
    early = evaluate_page_emit(
        alert,
        PACKETIZER_SIGNATURE,
        state_path=state,
        now=base + 24 * 3600 + 1,
    )
    assert not early.emit
    week = evaluate_page_emit(
        alert,
        PACKETIZER_SIGNATURE,
        state_path=state,
        now=base + 7 * 24 * 3600,
    )
    assert week.emit
    assert week.reason == "still_present_24h"


def _blank_fp_finding(message: str) -> dict:
    return {
        "severity": "critical",
        "scope": "pdone",
        "automation": "worker",
        "message": message,
        "fingerprint": "",
        "last_seen_fingerprint": "",
    }


def _blank_fp_alert(*messages: str) -> dict:
    return {
        "source": "monitor",
        "condition_key": "blank-fp-lane",
        "summary": "needs decision",
        "findings": [_blank_fp_finding(message) for message in messages],
    }


def test_blank_fingerprint_same_normalized_text_dedups(tmp_path: Path):
    state = tmp_path / "state.json"
    state.write_text("{}\n", encoding="utf-8")
    same_a = "Cron Failed   at 2026-12-01T10:00:00+00:00 id deadbeef01234567"
    same_b = "cron failed at 2026-12-02T08:30:00Z id ABCDEF0123456789"
    other = "disk quota exceeded on the build volume"
    base = 1_700_000_000.0
    first = evaluate_page_emit(
        _blank_fp_alert(same_a),
        "blank-fp",
        state_path=state,
        now=base,
    )
    assert first.emit
    second = evaluate_page_emit(
        _blank_fp_alert(same_a, same_b),
        "blank-fp",
        state_path=state,
        now=base + 30,
    )
    assert not second.emit
    assert second.fingerprint == first.fingerprint
    third = evaluate_page_emit(
        _blank_fp_alert(other),
        "blank-fp",
        state_path=state,
        now=base + 60,
    )
    assert third.emit
    assert third.fingerprint != first.fingerprint


def test_still_present_24h_re_remind(tmp_path: Path, monkeypatch):
    state = tmp_path / "state.json"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    alert = _supervisor_alert([CRITICAL_CRON])
    fp = critical_fingerprint(alert)
    base = 1_700_000_000.0
    record_notified_critical_fingerprint(
        PACKETIZER_CONDITION_KEY,
        fp,
        critical_keys=critical_finding_keys(alert),
        state_path=state,
        now=base,
    )
    verdict = evaluate_page_emit(
        alert,
        PACKETIZER_SIGNATURE,
        state_path=state,
        now=base + NOTIFY_REMIND_SECONDS,
    )
    assert verdict.emit
    assert verdict.reason == "still_present_24h"


def test_condition_returned_after_cleared(tmp_path: Path, monkeypatch):
    state = tmp_path / "state.json"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    alert = _supervisor_alert([CRITICAL_CRON])
    fp = critical_fingerprint(alert)
    record_notified_critical_fingerprint(
        PACKETIZER_CONDITION_KEY,
        fp,
        critical_keys=critical_finding_keys(alert),
        state_path=state,
    )
    verdict_warn = evaluate_page_emit(
        _supervisor_alert([]), PACKETIZER_SIGNATURE, state_path=state
    )
    assert not verdict_warn.emit
    verdict_back = evaluate_page_emit(alert, PACKETIZER_SIGNATURE, state_path=state)
    assert verdict_back.emit
    assert verdict_back.reason == "condition_returned"


def test_corrupt_notify_state_fails_open(tmp_path: Path, monkeypatch):
    state = tmp_path / "state.json"
    state.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    alert = _supervisor_alert([CRITICAL_CRON])
    verdict = evaluate_page_emit(alert, PACKETIZER_SIGNATURE, state_path=state)
    assert verdict.emit
    assert verdict.reason == "critical_changed"


def test_normalize_condition_key_strips_hex_ids():
    alert = {
        "condition_key": "pd-one-supervisor-audit:deadbeef01234567",
        "source": "x",
    }
    assert normalize_condition_key(alert) == "pd-one-supervisor-audit:<id>"


def test_first_pass_notify_suppressed_does_not_change_admission(
    tmp_path: Path, monkeypatch
):
    gate = types.ModuleType("failure_autofix_admission_gate")
    allow = types.ModuleType("failure_autofix_allowlist")
    thin = types.ModuleType("failure_autofix_thin_llm")

    class _Decision:
        reason = "unresolvable_latched"
        signature = PACKETIZER_SIGNATURE
        invoke_agent = False

        def as_dict(self):
            return {
                "reason": self.reason,
                "signature": self.signature,
                "invoke_agent": False,
            }

    gate.cheap_reject = lambda alert, now=None: _Decision()
    gate.decide = lambda alert, now=None, force=False: _Decision()
    gate.record_verdict = lambda *args, **kwargs: None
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

    state = tmp_path / "state.json"
    monkeypatch.setenv("FAILURE_AUTOFIX_ADMISSION_STATE", str(state))
    alert = {
        "source": "automation-self-heal-monitor",
        "event_type": "pd-one.incident",
        "condition_key": "automation-self-heal-monitor|cron-systemd",
        "severity": "error",
        "findings": [DEPLOY],
    }
    from scripts import failure_autofix_first_pass as first_pass

    first_pass.RECEIPT_PATH = tmp_path / "first_pass.jsonl"
    first_pass.NOTIFICATION_ROUTER = tmp_path / "missing-router.py"
    first_pass.NOTIFICATION_ROUTER_PYTHON = str(tmp_path / "missing-python")
    first = first_pass.run_first_pass(
        dict(alert),
        now=1_000_000.0,
        allowlist_fn=allow.try_allowlist_repair,
    )
    assert first["notify"] is True
    repeat = first_pass.run_first_pass(
        dict(alert),
        now=1_000_100.0,
        allowlist_fn=allow.try_allowlist_repair,
    )
    assert repeat["notify"] is False
    assert repeat["reason"] == "suppressed_unchanged"
    assert repeat["admission"] == first["admission"]


