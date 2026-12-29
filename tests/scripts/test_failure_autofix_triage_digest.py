"""Triage failures page unless a packetizer payload is confirmed warning-only."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

from scripts.failure_autofix_page import demote_warning_only_triage_failure

PACKETIZER_SOURCE = "PD One Automation Supervisor Packetizer"
BENIGN_REASON = "supervisor audit emitted new/uncooldowned findings"
HOST_DIGEST = Path(
    "/home/prodesign/.hermes/state/failure-autofix-admission/triage_digest.jsonl"
)


def _audit_detail(
    findings: list[str],
    *,
    rc: int = 0,
    reasons: list[str] | None = None,
) -> str:
    payload = {
        "audit_findings": "\n".join(findings),
        "audit_signature": "synthetic-audit-signature",
        "checks": [
            {
                "duration_s": 1.25,
                "name": "pd_one_supervisor_audit",
                "rc": rc,
                "stderr_tail": "",
                "stdout_tail": "\n".join(findings),
            }
        ],
        "reasons": [BENIGN_REASON] if reasons is None else reasons,
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _packetizer_alert(
    findings: list[str],
    *,
    rc: int = 0,
    reasons: list[str] | None = None,
    detail: str | None = None,
    severity: str = "warning",
) -> dict:
    return {
        "automation_incident": {
            "action_taken": "none",
            "condition_key": "pd-one-supervisor-audit:packetizer",
            "kind": "automation.condition_finding",
            "repair_class": "unsafe",
            "verification": "audit",
        },
        "detail": detail if detail is not None else _audit_detail(
            findings, rc=rc, reasons=reasons
        ),
        "event_type": "pd-one.incident",
        "severity": severity,
        "source": PACKETIZER_SOURCE,
        "summary": "pd one deterministic supervisor audit found new actionable evidence",
    }


WARNING_LINES = [
    "- [warning] wrapper-x: missing guarded-triage marker in script-y",
    "- [warning] wrapper-z: advisory marker missing",
]
WARNING_PACKETIZER = _packetizer_alert(WARNING_LINES)
CRITICAL_PACKETIZER = _packetizer_alert(
    [
        "- [critical] job-a: cron job failed",
        *WARNING_LINES,
    ]
)
CRON_FAILURE = {
    "detail": "cron job nightly-sync failed with exit 1\nlast error: wrapper exited",
    "event_type": "pd-one.failure",
    "severity": "error",
    "source": "nightly-sync",
    "summary": "cron job failed",
}


def _triage_failed() -> dict:
    return {
        "outcome": "triage_failed",
        "notify": True,
        "reason": "thin LLM returned unparseable output",
    }


def _digest_path(tmp_path: Path) -> Path:
    return tmp_path / "triage_digest.jsonl"


def _read_digest(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_all_warning_packet_is_suppressed_and_recorded(tmp_path: Path):
    digest = _digest_path(tmp_path)
    outcome = _triage_failed()
    demoted = demote_warning_only_triage_failure(
        WARNING_PACKETIZER,
        outcome,
        signature="packetizer-sig",
        digest_path=digest,
        now=1_700_000_000.0,
    )
    assert demoted["outcome"] == "digest_only"
    assert demoted["notify"] is False
    assert outcome["notify"] is True
    rows = _read_digest(digest)
    assert len(rows) == 1
    row = rows[0]
    assert row["ts"] == 1_700_000_000
    assert row["source"] == PACKETIZER_SOURCE
    assert row["signature"] == "packetizer-sig"
    assert row["warning_count"] == 2
    assert row["warnings"] == WARNING_LINES
    assert row["reason"] == "thin LLM returned unparseable output"
    assert len(row["summary"]) <= 200
    assert HOST_DIGEST.exists() is False


def test_packet_with_one_critical_row_pages(tmp_path: Path):
    digest = _digest_path(tmp_path)
    kept = demote_warning_only_triage_failure(
        CRITICAL_PACKETIZER,
        _triage_failed(),
        digest_path=digest,
        now=1_700_000_000.0,
    )
    assert kept["outcome"] == "triage_failed"
    assert kept["notify"] is True
    assert _read_digest(digest) == []


def test_truncated_json_pages(tmp_path: Path):
    digest = _digest_path(tmp_path)
    full = _audit_detail(WARNING_LINES)
    truncated = full[40:]
    alert = _packetizer_alert(WARNING_LINES, detail=truncated)
    kept = demote_warning_only_triage_failure(
        alert,
        _triage_failed(),
        digest_path=digest,
        now=1_700_000_000.0,
    )
    assert kept["outcome"] == "triage_failed"
    assert kept["notify"] is True
    assert _read_digest(digest) == []


def test_plain_text_cron_failure_pages(tmp_path: Path):
    digest = _digest_path(tmp_path)
    kept = demote_warning_only_triage_failure(
        CRON_FAILURE,
        _triage_failed(),
        digest_path=digest,
        now=1_700_000_000.0,
    )
    assert kept["outcome"] == "triage_failed"
    assert kept["notify"] is True
    assert _read_digest(digest) == []


def test_eighty_finding_rows_page(tmp_path: Path):
    digest = _digest_path(tmp_path)
    lines = [f"- [warning] wrapper-{index}: advisory marker missing" for index in range(80)]
    alert = _packetizer_alert(lines)
    kept = demote_warning_only_triage_failure(
        alert,
        _triage_failed(),
        digest_path=digest,
        now=1_700_000_000.0,
    )
    assert kept["outcome"] == "triage_failed"
    assert kept["notify"] is True
    assert _read_digest(digest) == []


def test_nonzero_audit_rc_pages(tmp_path: Path):
    digest = _digest_path(tmp_path)
    alert = _packetizer_alert(
        WARNING_LINES,
        rc=1,
        reasons=["supervisor audit exited 1 (new/uncooldowned signature)"],
    )
    kept = demote_warning_only_triage_failure(
        alert,
        _triage_failed(),
        digest_path=digest,
        now=1_700_000_000.0,
    )
    assert kept["outcome"] == "triage_failed"
    assert kept["notify"] is True
    assert _read_digest(digest) == []


def test_failed_record_write_pages(tmp_path: Path):
    blocked = tmp_path / "triage_digest.jsonl"
    blocked.mkdir()
    kept = demote_warning_only_triage_failure(
        WARNING_PACKETIZER,
        _triage_failed(),
        digest_path=blocked,
        now=1_700_000_000.0,
    )
    assert kept["outcome"] == "triage_failed"
    assert kept["notify"] is True


def test_successful_triage_is_unchanged_on_warning_only_batch(tmp_path: Path):
    digest = _digest_path(tmp_path)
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
        digest_path=digest,
        now=1_700_000_000.0,
    )
    assert kept["outcome"] == "needs_input"
    assert kept["notify"] is True
    assert _read_digest(digest) == []


def test_parse_failure_on_confirmed_warning_packet_goes_to_digest(tmp_path: Path):
    digest = _digest_path(tmp_path)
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
        digest_path=digest,
        now=1_700_000_000.0,
    )
    assert demoted["outcome"] == "digest_only"
    assert demoted["notify"] is False
    assert _read_digest(digest)


def test_digest_redacts_secrets_and_mentions(tmp_path: Path):
    digest = _digest_path(tmp_path)
    alert = _packetizer_alert(
        ["- [warning] wrapper-x: token=super-secret @ops-bot check"]
    )
    alert["summary"] = "audit found token=super-secret for @ops-bot"
    demoted = demote_warning_only_triage_failure(
        alert,
        {
            "outcome": "triage_failed",
            "notify": True,
            "reason": "password=hunter2 mentioned @ops-bot",
        },
        digest_path=digest,
        now=1_700_000_000.0,
    )
    assert demoted["notify"] is False
    blob = digest.read_text(encoding="utf-8")
    assert "super-secret" not in blob
    assert "hunter2" not in blob
    assert "@ops-bot" not in blob
    assert "[REDACTED]" in blob
    assert "[mention]" in blob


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


def _receipt(path: Path) -> dict:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines
    return json.loads(lines[-1])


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
    receipt = _receipt(tmp_path / "first_pass.jsonl")
    assert receipt["ts"] == 1_700_000_000
    assert receipt["source"] == PACKETIZER_SOURCE
    assert receipt["admission"]["signature"] == "packetizer"
    assert receipt["ok"] is False
    digest = _read_digest(tmp_path / "triage_digest.jsonl")
    assert len(digest) == 1
    assert digest[0]["signature"] == "packetizer"
    assert HOST_DIGEST.exists() is False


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
    receipt = _receipt(tmp_path / "first_pass.jsonl")
    assert receipt["ts"] == 1_700_000_000
    assert receipt["source"] == PACKETIZER_SOURCE
    assert receipt["admission"]["signature"] == "packetizer"
    assert receipt["ok"] is False
    assert _read_digest(tmp_path / "triage_digest.jsonl") == []


def test_first_pass_plain_text_cron_failure_still_pages(tmp_path: Path, monkeypatch):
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
        dict(CRON_FAILURE),
        now=1_700_000_000.0,
        allowlist_fn=allow.try_allowlist_repair,
        thin_llm_fn=fake_thin,
    )
    assert result["outcome"] == "triage_failed"
    assert result["notify"] is True
    assert pages
    receipt = _receipt(tmp_path / "first_pass.jsonl")
    assert receipt["ts"] == 1_700_000_000
    assert receipt["source"] == "nightly-sync"
    assert receipt["admission"]["signature"] == "packetizer"
    assert receipt["ok"] is False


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
    assert _read_digest(tmp_path / "triage_digest.jsonl") == []


def test_first_pass_failed_digest_write_still_pages(tmp_path: Path, monkeypatch):
    first_pass, pages, _recorded, allow = _stub_first_pass(monkeypatch, tmp_path)
    (tmp_path / "triage_digest.jsonl").mkdir()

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
    assert result["outcome"] == "triage_failed"
    assert result["notify"] is True
    assert pages
