#!/usr/bin/env python3
"""Mattermost body for a failure-autofix needs-decision page.

The source event should pass ``findings``: a list of objects. Each object
uses ``kind``, ``unit`` or ``job_id``, ``error`` (the last error line), and
optionally ``action``, ``since``, and ``hit_count``. The same list may sit on
``automation_incident.findings``.

The self-heal monitor sends ``detail`` as the markdown report instead. Finding
bullets look like ``- **kind** `unit` — … last error: … Action: …`` and sit
under ``### Needs review / approval``. The parser accepts that bold and those
backticks, uses the ``last error:`` text (or the whole detail when it is
absent), and takes ``Action:`` as the action. The report header, ``Checked:``,
``Mode:``, ``Guardrails:``, and low-severity sections are ignored.
``hermes-deploy-drift.service`` still counts from a low-severity section.

``hermes-deploy-drift.service`` also stays on the page when the producer
parked it on ``suppressed_findings`` or ``downgraded_findings``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

DRIFT_UNIT = "hermes-deploy-drift.service"
FINDING_CAP = 5
ERROR_LIMIT = 200
DETAIL_LIMIT = 500
SUMMARY_LIMIT = 200
# Unchanged facts page again after a week. 0 or "off" disables the reminder.
NOTIFY_REMIND_SECONDS = 7 * 24 * 3600
_TAIPEI = ZoneInfo("Asia/Taipei")
_LOG = logging.getLogger(__name__)
_DEFAULT_STATE = Path(
    "/home/prodesign/.hermes/state/failure-autofix-admission/state.json"
)
_DEFAULT_DECISIONS = Path(
    "/home/prodesign/.hermes/state/failure-autofix-admission/decisions.jsonl"
)
_DEFAULT_FIRST_PASS_RECEIPTS = Path(
    "/home/prodesign/.hermes/state/failure-autofix-admission/first_pass.jsonl"
)
_DEFAULT_TRIAGE_DIGEST = _DEFAULT_FIRST_PASS_RECEIPTS.with_name("triage_digest.jsonl")
_CRITICAL_SEVERITIES = frozenset({"critical", "error"})
_PACKETIZER_SOURCE = "PD One Automation Supervisor Packetizer"
_PACKETIZER_EVENT = "pd-one.incident"
_BENIGN_AUDIT_REASON = "supervisor audit emitted new/uncooldowned findings"
_AUDIT_CHECK_NAME = "pd_one_supervisor_audit"
_AUDIT_FINDING_CAP = 80
_DETAIL_TRUNCATION = 12000
_DIGEST_SUMMARY_LIMIT = 200
_DIGEST_WARNING_LIMIT = 10
_DIGEST_WARNING_TEXT_LIMIT = 200
_AUDIT_LINE = re.compile(
    r"^- \[(?P<severity>warning|critical)\] (?P<automation>.+?): (?P<message>.*)$"
)
_MENTION = re.compile(r"(?<!\w)@[\w.-]+")
_FP_TS = re.compile(r"\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:[+-]\d{2}:?\d{2}|Z)?")
_FP_HEX = re.compile(r"\b[0-9a-f]{8,64}\b", re.IGNORECASE)
_FP_EPOCH = re.compile(r"\b\d{10,13}\b")
_SECRET_NAME = (
    r"password|passwd|token|api[_-]?key|secret|authorization|"
    r"credential|access[_-]?key|private[_-]?key"
)
_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
_ASSIGN = re.compile(rf"(?i)\b({_SECRET_NAME})\b(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+)")
_JSON_SECRET = re.compile(
    rf"(?i)([\"']?(?:{_SECRET_NAME})[\"']?\s*:\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)
_ENV = re.compile(
    r"(?i)\b(?:export\s+)?([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|"
    r"API_KEY|APIKEY|CREDENTIAL|AUTHORIZATION)[A-Z0-9_]*)\s*=\s*\S+"
)
_LINE = re.compile(
    r"^(?P<kind>[a-z][a-z0-9_]{2,})\s+"
    r"(?P<ident>.+?)\s+"
    r"[—–-]+\s+(?P<rest>.+)$"
)
_BULLET = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
_BOLD_KIND = re.compile(r"^(?:\*\*|__)(?P<kind>[a-z][a-z0-9_]{2,})(?:\*\*|__)")
_TICK_IDENT = re.compile(r"^([a-z][a-z0-9_]{2,}\s+)`([^`]+)`")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_META_LINE = re.compile(r"(?i)^(checked|mode|guardrails)\s*:")
_SKIP_HEADING = re.compile(
    r"(?i)\b(guardrail|low|info|informational|notice|healthy|resolved|"
    r"suppressed|downgraded|clean|passed|ok)\b"
)
_KEEP_HEADING = re.compile(
    r"(?i)(needs review|approval|action required|actionable|\berror\b|"
    r"\bcritical\b|\bfail)"
)
_LAST_ERROR = re.compile(r"(?i)\blast error:\s*")
_LEADING_MARK = re.compile(r"^[●•]\s*")
_UNIT_SUFFIXES = (".service", ".timer", ".socket", ".path")
_SAFE_UNIT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:-]{0,120}$")
_GENERIC_OFFERS = (
    "signature is latched after a prior blocked repair",
    "do not re-burn llm",
    "approve a manual fix or clear the latch",
    "latched recurrence; approve manual action",
    "approve a bounded manual repair or extend the allowlist",
    "human decision required; do not auto-retry",
)
_SUPPRESSED_KEYS = ("suppressed_findings", "downgraded_findings", "paused_findings")
_NESTED_KEYS = ("automation_incident", "report")
_PROSE_KEYS = ("detail", "body", "message", "report")


@dataclass(frozen=True)
class Finding:
    kind: str
    unit: str
    job_id: str
    error: str
    action: str
    since: str
    hit_count: int | None
    severity: str = ""
    scope: str = ""
    automation: str = ""


@dataclass(frozen=True)
class PageChange:
    """Critical finding set delta since the last human notification for a signature."""

    added_keys: tuple[str, ...]
    removed_keys: tuple[str, ...]
    added_findings: tuple[Finding, ...]
    warning_count: int


@dataclass(frozen=True)
class PageEmitVerdict:
    emit: bool
    reason: str
    fingerprint: str
    change: PageChange | None


def redact(value: str) -> str:
    """Drop tokens, secret assignments, and env values before they hit a page."""
    text = "".join(ch for ch in str(value or "") if ch in "\n\t" or ord(ch) >= 32)
    text = _ENV.sub(r"\1=[REDACTED]", text)
    text = _BEARER.sub("Bearer [REDACTED]", text)
    text = _ASSIGN.sub(r"\1\2[REDACTED]", text)
    text = _JSON_SECRET.sub(r"\1[REDACTED]", text)
    return text


def _redact_digest_text(value: str) -> str:
    """Redact secrets and @mentions before a digest line is stored."""
    return _MENTION.sub("[mention]", redact(value))


def format_tpe(value: Any) -> str | None:
    """Format an epoch or ISO timestamp as ``YYYY-MM-DD HH:MM TPE``."""
    epoch = _epoch(value)
    if epoch is None:
        return None
    local = datetime.fromtimestamp(epoch, _TAIPEI)
    return local.strftime("%Y-%m-%d %H:%M TPE")


def latch_times_from_state(
    signature: str,
    state_path: Path | None = None,
) -> tuple[float | None, float | None]:
    """Return ``(last_verdict_at, unresolvable_until)`` for a latched signature."""
    if not str(signature or "").strip():
        return None, None
    path = state_path if state_path is not None else _state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None, None
    signatures = data.get("signatures") if isinstance(data, dict) else None
    slot = signatures.get(signature) if isinstance(signatures, dict) else None
    if not isinstance(slot, dict):
        return None, None
    tried = _epoch(slot.get("last_verdict_at") or slot.get("last_llm_at"))
    until = _epoch(slot.get("unresolvable_until"))
    return tried, until


def _decisions_path() -> Path:
    env = os.environ.get("FAILURE_AUTOFIX_ADMISSION_DECISIONS")
    if env:
        return Path(env)
    return _DEFAULT_DECISIONS


def append_admission_decision(
    row: dict[str, Any],
    *,
    decisions_path: Path | None = None,
) -> None:
    """Append one receipt line to ``decisions.jsonl`` (best-effort)."""
    path = decisions_path if decisions_path is not None else _decisions_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass


def _normalize_fingerprint_message(text: str) -> str:
    msg = redact(str(text or ""))
    msg = _FP_TS.sub("<ts>", msg)
    msg = _FP_HEX.sub("<id>", msg)
    msg = _FP_EPOCH.sub("<ts>", msg)
    msg = re.sub(r"last_run_at=\S+", "last_run_at=<ts>", msg, flags=re.IGNORECASE)
    msg = re.sub(
        r"last_run_at \d+(?:\.\d+)? minutes ago",
        "last_run_at <age> minutes ago",
        msg,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", msg).strip()[:500]


def effective_severity(finding: Finding) -> str:
    explicit = str(finding.severity or "").strip().lower()
    if explicit:
        return explicit
    blob = " ".join(
        (finding.kind, finding.error, finding.action, finding.automation)
    ).lower()
    if "guarded-triage" in blob or "guarded triage" in blob:
        return "warning"
    if finding.kind in {"cron_job_failed", "systemd_user_unit_failed"}:
        return "critical"
    if finding.unit.endswith(_UNIT_SUFFIXES) and finding.error:
        return "critical"
    if finding.job_id:
        return "critical"
    return "warning"


def finding_key(finding: Finding) -> str:
    """Stable key: severity|scope|automation|normalized message (timestamps stripped)."""
    severity = effective_severity(finding)
    scope = (
        finding.scope
        or finding.unit
        or finding.job_id
        or finding.automation
        or "unknown"
    )
    automation = finding.automation or finding.kind or "finding"
    message = _normalize_fingerprint_message(
        finding.error or finding.action or finding.kind
    )
    return f"{severity}|{scope}|{automation}|{message}"


def _critical_findings(alert: dict[str, Any]) -> list[Finding]:
    return [
        item
        for item in collect_findings(alert)
        if effective_severity(item) in _CRITICAL_SEVERITIES
    ]


def critical_finding_keys(alert: dict[str, Any]) -> list[str]:
    return sorted(finding_key(item) for item in _critical_findings(alert))


_KEEP_PAGE_OUTCOMES = frozenset({"fixed", "needs_input", "supervisor_failed"})


def _triage_digest_path(digest_path: Path | None = None) -> Path:
    if digest_path is not None:
        return digest_path
    env = os.environ.get("FAILURE_AUTOFIX_TRIAGE_DIGEST")
    if env:
        return Path(env)
    receipts = os.environ.get("FAILURE_AUTOFIX_FIRST_PASS_RECEIPTS")
    if receipts:
        return Path(receipts).with_name("triage_digest.jsonl")
    for name in (
        "scripts.failure_autofix_first_pass",
        "failure_autofix_first_pass",
    ):
        module = sys.modules.get(name)
        receipt = getattr(module, "RECEIPT_PATH", None) if module is not None else None
        if isinstance(receipt, Path):
            return receipt.with_name("triage_digest.jsonl")
    return _DEFAULT_TRIAGE_DIGEST


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def append_triage_digest(
    row: dict[str, Any],
    *,
    digest_path: Path | None = None,
) -> bool:
    """Durably append one digest line. False means the caller must page."""
    path = _triage_digest_path(digest_path)
    if os.environ.get("PYTEST_CURRENT_TEST") and path == _DEFAULT_TRIAGE_DIGEST:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        _fsync_dir(path.parent)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _packetizer_detail(alert: dict[str, Any]) -> dict[str, Any] | None:
    detail = alert.get("detail")
    if not isinstance(detail, str):
        return None
    if len(detail) >= _DETAIL_TRUNCATION:
        return None
    stripped = detail.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _audit_check_rc_ok(checks: Any) -> bool:
    if not isinstance(checks, list) or not checks:
        return False
    matched = False
    for item in checks:
        if not isinstance(item, dict):
            return False
        if str(item.get("name") or "") != _AUDIT_CHECK_NAME:
            continue
        matched = True
        rc = item.get("rc")
        if isinstance(rc, bool) or not isinstance(rc, int) or rc != 0:
            return False
    return matched


def _parse_audit_finding_lines(raw: Any) -> list[tuple[str, str]] | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    parsed: list[tuple[str, str]] = []
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        match = _AUDIT_LINE.match(text)
        if match is None:
            return None
        parsed.append((match.group("severity"), text))
    if not parsed or len(parsed) >= _AUDIT_FINDING_CAP:
        return None
    return parsed


def confirmed_warning_only_packetizer(
    alert: dict[str, Any],
) -> list[str] | None:
    """Return warning lines only when the packetizer payload is fully confirmed.

    Other producers (plain-text cron/systemd, self-heal markdown, structured
    ``findings`` lists) stay on the paging path: their finding inventory is
    not positively complete here.
    """
    try:
        if str(alert.get("source") or "") != _PACKETIZER_SOURCE:
            return None
        if str(alert.get("event_type") or "") != _PACKETIZER_EVENT:
            return None
        outer = str(alert.get("severity") or "").strip().lower()
        if outer != "warning":
            return None
        detail = _packetizer_detail(alert)
        if detail is None:
            return None
        reasons = detail.get("reasons")
        if reasons != [_BENIGN_AUDIT_REASON]:
            return None
        if not _audit_check_rc_ok(detail.get("checks")):
            return None
        rows = _parse_audit_finding_lines(detail.get("audit_findings"))
        if rows is None:
            return None
        if any(severity != "warning" for severity, _line in rows):
            return None
        return [line for _severity, line in rows]
    except Exception:  # health: allow BLE001 -- any confirmation failure must page, never crash first-pass
        _LOG.exception("packetizer warning-only confirmation failed")
        return None


def _digest_signature(alert: dict[str, Any], signature: str) -> str:
    explicit = str(signature or "").strip()
    if explicit:
        return explicit
    nested = alert.get("automation_incident")
    if isinstance(nested, dict):
        nested_key = str(nested.get("condition_key") or "").strip()
        if nested_key:
            return nested_key
    condition = str(alert.get("condition_key") or "").strip()
    if condition:
        return condition
    detail = _packetizer_detail(alert) or {}
    return str(detail.get("audit_signature") or "").strip()


def _digest_record(
    alert: dict[str, Any],
    outcome: dict[str, Any],
    warnings: list[str],
    *,
    signature: str,
    now: float,
) -> dict[str, Any]:
    summary = _redact_digest_text(str(alert.get("summary") or ""))[:_DIGEST_SUMMARY_LIMIT]
    reason = _redact_digest_text(
        str(outcome.get("reason") or "triage failed on a warning-only batch")
    )
    clipped = [
        _redact_digest_text(item)[:_DIGEST_WARNING_TEXT_LIMIT]
        for item in warnings[:_DIGEST_WARNING_LIMIT]
    ]
    return {
        "ts": int(now),
        "source": _redact_digest_text(str(alert.get("source") or "")),
        "summary": summary,
        "signature": _redact_digest_text(_digest_signature(alert, signature)),
        "warning_count": len(warnings),
        "warnings": clipped,
        "reason": reason,
    }


def demote_warning_only_triage_failure(
    alert: dict[str, Any],
    outcome: dict[str, Any],
    *,
    parsed: dict[str, Any] | None = None,
    first_outcome: str | None = None,
    signature: str = "",
    digest_path: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Keep a triage failure out of paging only for a confirmed warning-only packet.

    Suppression requires a durable digest append. Any parse gap, critical row,
    truncated detail, nonzero audit rc, outer error/critical severity, digest
    write failure, or exception keeps the pre-#179 paging behavior. Successful
    triage outcomes stay unchanged.
    """
    try:
        current = str(outcome.get("outcome") or "")
        parsed_value = str((parsed or {}).get("outcome") or "")
        first_value = str(first_outcome or "")
        triage_failed = "triage_failed" in {current, parsed_value, first_value}
        if not triage_failed:
            return outcome
        if current in _KEEP_PAGE_OUTCOMES:
            return outcome
        warnings = confirmed_warning_only_packetizer(alert)
        if not warnings:
            return outcome
        stamp = time.time() if now is None else now
        record = _digest_record(
            alert,
            outcome,
            warnings,
            signature=signature,
            now=stamp,
        )
        if not append_triage_digest(record, digest_path=digest_path):
            return outcome
        demoted = dict(outcome)
        demoted["outcome"] = "digest_only"
        demoted["notify"] = False
        if not str(demoted.get("reason") or "").strip():
            demoted["reason"] = "triage failed on a warning-only batch"
        return demoted
    except Exception:  # health: allow BLE001 -- any demotion failure must keep pre-#179 paging
        _LOG.exception("warning-only triage demotion failed")
        return outcome


def critical_fingerprint(alert: dict[str, Any]) -> str:
    keys = critical_finding_keys(alert)
    if not keys:
        return ""
    digest = hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()
    return digest[:32]


def facts_fingerprint(alert: dict[str, Any]) -> str:
    """Stable digest of critical facts used for notify deduplication."""
    return critical_fingerprint(alert)


def _remind_window_seconds() -> float | None:
    """Reminder interval. ``0`` or ``off`` disables unchanged re-posts."""
    raw: Any = NOTIFY_REMIND_SECONDS
    if isinstance(raw, str):
        token = raw.strip().lower()
        if token in {"0", "off"}:
            return None
        raw = float(token)
    if raw is None or raw <= 0:
        return None
    return float(raw)


def _unchanged_reminder_due(last_at: float | None, now: float) -> bool:
    window = _remind_window_seconds()
    if window is None or last_at is None:
        return False
    return now - last_at >= window


def _raw_finding_dicts(alert: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for container in _containers(alert):
        for key in ("findings", "details"):
            for item in _finding_items(container.get(key)):
                if isinstance(item, dict):
                    found.append(item)
    return found


def _stored_fp_blank(item: dict[str, Any], key: str) -> bool:
    return key in item and not str(item.get(key) or "").strip()


def _blank_stored_fingerprint(alert: dict[str, Any]) -> bool:
    """True when a finding's stored fingerprint or last_seen_fingerprint is empty."""
    for item in _raw_finding_dicts(alert):
        if _stored_fp_blank(item, "last_seen_fingerprint"):
            return True
        if _stored_fp_blank(item, "fingerprint"):
            return True
    return False


def _fingerprint_from_finding_text(alert: dict[str, Any]) -> str:
    """Stable id from normalized finding text (case, whitespace, timestamps, ids)."""
    texts: set[str] = set()
    for item in _critical_findings(alert):
        raw = item.error or item.action or item.kind
        normalized = _normalize_fingerprint_message(raw).lower()
        if normalized:
            texts.add(normalized)
    if not texts:
        return ""
    digest = hashlib.sha256("\n".join(sorted(texts)).encode("utf-8")).hexdigest()
    return digest[:32]


def _page_fingerprint(alert: dict[str, Any]) -> str:
    if _blank_stored_fingerprint(alert):
        derived = _fingerprint_from_finding_text(alert)
        if derived:
            return derived
    return facts_fingerprint(alert)


def _normalize_condition_key_text(text: str) -> str:
    msg = redact(str(text or ""))
    msg = _FP_TS.sub("<ts>", msg)
    msg = _FP_HEX.sub("<id>", msg)
    msg = _FP_EPOCH.sub("<ts>", msg)
    return re.sub(r"\s+", " ", msg).strip()[:400]


def normalize_condition_key(alert: dict[str, Any]) -> str:
    """Collapse recurring alerts to one notify lane (hex ids and timestamps stripped)."""
    explicit = str(alert.get("condition_key") or "").strip()
    if explicit:
        return _normalize_condition_key_text(explicit)
    source = str(alert.get("source") or "unknown").strip().lower()
    summary = _normalize_condition_key_text(
        str(alert.get("summary") or alert.get("title") or alert.get("detail") or "")
    )
    if summary:
        return f"{source}|{summary}"
    return source


def warning_count(alert: dict[str, Any]) -> int:
    return sum(
        1
        for item in collect_findings(alert)
        if effective_severity(item) not in _CRITICAL_SEVERITIES
    )


def _read_admission_state(path: Path) -> dict[str, Any] | None:
    """Return parsed state, or ``None`` when the file cannot be read (fail-open)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else {}


def _write_admission_state(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _load_signature_slot(
    signature: str,
    state_path: Path | None = None,
) -> dict[str, Any]:
    if not str(signature or "").strip():
        return {}
    path = state_path if state_path is not None else _state_path()
    data = _read_admission_state(path)
    if data is None:
        return {}
    signatures = data.get("signatures")
    if not isinstance(signatures, dict):
        return {}
    slot = signatures.get(signature)
    return dict(slot) if isinstance(slot, dict) else {}


def _write_signature_slot(
    signature: str,
    updates: dict[str, Any],
    *,
    state_path: Path | None = None,
) -> None:
    if not str(signature or "").strip():
        return
    path = state_path if state_path is not None else _state_path()
    data = _read_admission_state(path)
    if data is None:
        data = {}
    signatures = data.setdefault("signatures", {})
    if not isinstance(signatures, dict):
        signatures = {}
        data["signatures"] = signatures
    slot = signatures.get(signature)
    if not isinstance(slot, dict):
        slot = {}
    slot.update(updates)
    signatures[signature] = slot
    _write_admission_state(path, data)


def _load_condition_notify_slot(
    condition_key: str,
    state_path: Path | None = None,
) -> dict[str, Any] | None:
    """Return slot dict, or ``None`` when state is unreadable (fail-open)."""
    if not str(condition_key or "").strip():
        return {}
    path = state_path if state_path is not None else _state_path()
    data = _read_admission_state(path)
    if data is None:
        return None
    notify = data.get("condition_notify")
    if not isinstance(notify, dict):
        return {}
    slot = notify.get(condition_key)
    return dict(slot) if isinstance(slot, dict) else {}


def _write_condition_notify_slot(
    condition_key: str,
    updates: dict[str, Any],
    *,
    state_path: Path | None = None,
) -> None:
    if not str(condition_key or "").strip():
        return
    path = state_path if state_path is not None else _state_path()
    data = _read_admission_state(path)
    if data is None:
        data = {}
    notify = data.setdefault("condition_notify", {})
    if not isinstance(notify, dict):
        notify = {}
        data["condition_notify"] = notify
    slot = notify.get(condition_key)
    if not isinstance(slot, dict):
        slot = {}
    slot.update(updates)
    notify[condition_key] = slot
    _write_admission_state(path, data)


def _legacy_notify_slot(
    signature: str,
    state_path: Path | None = None,
) -> dict[str, Any]:
    legacy = _load_signature_slot(signature, state_path=state_path)
    fp = str(legacy.get("last_notified_critical_fingerprint") or "")
    if not fp:
        return {}
    return {
        "last_notified_fingerprint": fp,
        "last_notified_critical_keys": legacy.get("last_notified_critical_keys") or [],
        "last_notified_at": legacy.get("last_notified_critical_at"),
        "notified_before": True,
    }


def _persist_condition_seen(
    condition_key: str,
    *,
    fingerprint: str,
    cleared_since_notify: bool | None = None,
    state_path: Path | None = None,
) -> None:
    updates: dict[str, Any] = {"last_seen_fingerprint": fingerprint}
    if cleared_since_notify is not None:
        updates["cleared_since_notify"] = cleared_since_notify
    _write_condition_notify_slot(condition_key, updates, state_path=state_path)


def record_notified_critical_fingerprint(
    condition_key: str,
    fingerprint: str,
    *,
    critical_keys: list[str] | None = None,
    state_path: Path | None = None,
    now: float | None = None,
) -> None:
    now = time.time() if now is None else now
    keys = sorted(critical_keys or [])
    _write_condition_notify_slot(
        condition_key,
        {
            "last_notified_fingerprint": fingerprint,
            "last_notified_critical_keys": keys,
            "last_notified_at": now,
            "last_seen_fingerprint": fingerprint,
            "cleared_since_notify": False,
            "notified_before": True,
        },
        state_path=state_path,
    )


def _page_change(
    alert: dict[str, Any],
    previous_keys: set[str],
) -> PageChange:
    current = {finding_key(item): item for item in _critical_findings(alert)}
    added = tuple(sorted(set(current) - previous_keys))
    removed = tuple(sorted(previous_keys - set(current)))
    added_findings = tuple(current[key] for key in added if key in current)
    return PageChange(
        added_keys=added,
        removed_keys=removed,
        added_findings=added_findings,
        warning_count=warning_count(alert),
    )


def evaluate_page_emit(
    alert: dict[str, Any],
    signature: str,
    *,
    state_path: Path | None = None,
    now: float | None = None,
) -> PageEmitVerdict:
    """Return whether to emit a human page (per condition_key facts fingerprint)."""
    now = time.time() if now is None else now
    condition_key = normalize_condition_key(alert)
    fingerprint = _page_fingerprint(alert)
    slot = _load_condition_notify_slot(condition_key, state_path=state_path)
    state_unreadable = slot is None
    if state_unreadable:
        slot = {}
    elif not slot.get("last_notified_fingerprint"):
        slot = {**slot, **_legacy_notify_slot(signature, state_path=state_path)}
    last_fp = str(slot.get("last_notified_fingerprint") or "")
    seen_fp = str(slot.get("last_seen_fingerprint") or "")
    prev_keys = {
        str(key)
        for key in (slot.get("last_notified_critical_keys") or [])
        if str(key).strip()
    }
    change = _page_change(alert, prev_keys)
    cleared_since_notify = bool(slot.get("cleared_since_notify"))

    if not fingerprint:
        if not state_unreadable:
            _persist_condition_seen(
                condition_key,
                fingerprint="",
                cleared_since_notify=bool(last_fp),
                state_path=state_path,
            )
        return PageEmitVerdict(
            emit=False,
            reason="suppressed_warning_only",
            fingerprint="",
            change=change,
        )

    if state_unreadable:
        return PageEmitVerdict(
            emit=True,
            reason="critical_changed",
            fingerprint=fingerprint,
            change=change,
        )

    if cleared_since_notify:
        _persist_condition_seen(
            condition_key,
            fingerprint=fingerprint,
            cleared_since_notify=False,
            state_path=state_path,
        )
        return PageEmitVerdict(
            emit=True,
            reason="condition_returned",
            fingerprint=fingerprint,
            change=change,
        )

    # A repeat of the same fingerprint is not a new page just because
    # last_notified_fingerprint has not been recorded yet.
    if not last_fp and fingerprint != seen_fp:
        _persist_condition_seen(
            condition_key,
            fingerprint=fingerprint,
            state_path=state_path,
        )
        return PageEmitVerdict(
            emit=True,
            reason="critical_changed",
            fingerprint=fingerprint,
            change=change,
        )

    if fingerprint == last_fp or fingerprint == seen_fp:
        last_at = _epoch(slot.get("last_notified_at"))
        if _unchanged_reminder_due(last_at, now):
            _persist_condition_seen(
                condition_key,
                fingerprint=fingerprint,
                state_path=state_path,
            )
            return PageEmitVerdict(
                emit=True,
                reason="still_present_24h",
                fingerprint=fingerprint,
                change=change,
            )
        _persist_condition_seen(
            condition_key,
            fingerprint=fingerprint,
            state_path=state_path,
        )
        return PageEmitVerdict(
            emit=False,
            reason="suppressed_unchanged",
            fingerprint=fingerprint,
            change=change,
        )

    _persist_condition_seen(
        condition_key,
        fingerprint=fingerprint,
        state_path=state_path,
    )
    return PageEmitVerdict(
        emit=True,
        reason="critical_changed",
        fingerprint=fingerprint,
        change=change,
    )


def collect_findings(alert: dict[str, Any]) -> list[Finding]:
    """Structured findings, plus drift rows the producer tried to park."""
    raw_items: list[Any] = []
    for container in _containers(alert):
        raw_items.extend(_finding_items(container.get("findings")))
        raw_items.extend(_finding_items(container.get("details")))
        for key in _SUPPRESSED_KEYS:
            for item in _finding_items(container.get(key)):
                if _item_is_drift(item):
                    raw_items.append(item)
    findings = _dedupe(_normalize_item(item) for item in raw_items)
    if findings:
        return findings
    return _dedupe(_findings_from_text(alert))


def concrete_decision(
    alert: dict[str, Any],
    *,
    reason: str,
    offer: str,
    signature: str,
    page_change: PageChange | None = None,
) -> str:
    """One plain sentence for the decision line (no latch wording)."""
    command = ""
    drift = ""
    for finding in collect_findings(alert):
        if _is_drift(finding):
            drift = drift or f"OK to inspect `{DRIFT_UNIT}`?"
            continue
        command = _reset_failed_decision(finding)
        if command:
            break
    if command:
        return command
    if drift:
        return drift
    if not _is_generic(offer):
        return _one_line(redact(offer), 240)
    if page_change and page_change.added_findings:
        first = page_change.added_findings[0]
        target = first.unit or first.job_id or first.automation or first.scope
        if target:
            return (
                f"Review the new critical issue on `{redact(target)}` "
                "and approve a bounded manual repair if needed."
            )
        return "Review the new critical issue and approve a bounded manual repair if needed."
    if reason == "unresolvable_latched":
        return (
            "Automation repair is paused for this class; "
            "approve a bounded manual repair or extend the allowlist."
        )
    return "Approve a bounded manual repair or extend the allowlist."


def render_needs_decision_page(
    alert: dict[str, Any],
    *,
    reason: str,
    offer: str,
    signature: str = "",
    latch_tried_at: Any = None,
    latch_until: Any = None,
    page_change: PageChange | None = None,
) -> tuple[str, str]:
    """Return ``(markdown, decision)``."""
    _ = latch_tried_at, latch_until  # latch metadata kept for API compatibility
    source = redact(str(alert.get("source") or "unknown"))
    decision = concrete_decision(
        alert,
        reason=reason,
        offer=offer,
        signature=signature,
        page_change=page_change,
    )
    lines = [
        (
            "**Status:** Failure autofix needs a human decision "
            "(first-pass, no retry storm)"
        ),
        f"**Source:** `{source}`",
    ]
    if page_change and (page_change.added_keys or page_change.removed_keys):
        lines.append("**Change since last notice:**")
        if page_change.added_keys:
            lines.append(f"- Added {len(page_change.added_keys)} critical item(s).")
        if page_change.removed_keys:
            lines.append(f"- Cleared {len(page_change.removed_keys)} critical item(s).")
    findings = _findings_for_display(alert, page_change)
    if findings:
        lines.append("**Findings:**")
        lines.extend(_format_finding(item) for item in findings[:FINDING_CAP])
        extra = len(findings) - FINDING_CAP
        if extra > 0:
            lines.append(f"- +{extra} more")
    else:
        lines.extend(_summary_lines(alert))
    warn_n = page_change.warning_count if page_change else warning_count(alert)
    if warn_n:
        lines.append(
            f"**Warnings:** {warn_n} non-critical item(s) tracked (not shown)."
        )
    lines.append(f"**Decision:** {decision}")
    return "\n".join(lines), decision


def _findings_for_display(
    alert: dict[str, Any],
    page_change: PageChange | None,
) -> list[Finding]:
    if page_change is None:
        return collect_findings(alert)
    critical = _critical_findings(alert)
    if not critical:
        return collect_findings(alert)
    if page_change.added_findings and not page_change.removed_keys:
        return list(page_change.added_findings)
    return critical


def _state_path() -> Path:
    env = os.environ.get("FAILURE_AUTOFIX_ADMISSION_STATE")
    if env:
        return Path(env)
    gate = sys.modules.get("failure_autofix_admission_gate")
    path = getattr(gate, "STATE_PATH", None) if gate is not None else None
    if isinstance(path, Path):
        return path
    return _DEFAULT_STATE


def _epoch(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            parsed = value.replace(tzinfo=UTC)
        else:
            parsed = value
        return parsed.timestamp()
    if isinstance(value, (int, float)):
        num = float(value)
        if num > 10_000_000_000:
            num /= 1000.0
        return num if num > 0 else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.isdigit():
        return _epoch(int(text))
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _containers(alert: dict[str, Any]) -> list[dict[str, Any]]:
    containers = [alert]
    for key in _NESTED_KEYS:
        nested = alert.get(key)
        if isinstance(nested, dict):
            containers.append(nested)
    return containers


def _finding_items(value: Any) -> list[Any]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, (dict, str))]
    return []


def _item_is_drift(item: Any) -> bool:
    if isinstance(item, str):
        return DRIFT_UNIT in item
    if not isinstance(item, dict):
        return False
    for key in ("unit", "service", "job_id", "job", "id"):
        if str(item.get(key) or "").strip() == DRIFT_UNIT:
            return True
    return False


def _dedupe(items) -> list[Finding]:
    findings: list[Finding] = []
    seen: set[tuple[str, str, str, str]] = set()
    for finding in items:
        if finding is None:
            continue
        ident = (finding.kind, finding.unit, finding.job_id, finding.error[:80])
        if ident in seen:
            continue
        seen.add(ident)
        findings.append(finding)
    return findings


def _normalize_item(item: Any) -> Finding | None:
    if isinstance(item, str):
        return _normalize_text(item)
    if isinstance(item, dict):
        return _normalize_dict(item)
    return None


def _normalize_dict(raw: dict[str, Any]) -> Finding | None:
    kind = str(raw.get("kind") or raw.get("type") or raw.get("class") or "").strip()
    unit = str(raw.get("unit") or raw.get("service") or "").strip()
    job_id = str(raw.get("job_id") or raw.get("job") or "").strip()
    if job_id == unit:
        job_id = ""
    error = str(raw.get("error") or raw.get("last_error") or raw.get("message") or "")
    action = str(raw.get("action") or raw.get("suggested_action") or "").strip()
    if not action:
        error, action = _split_action(error)
    since = str(
        raw.get("since")
        or raw.get("since_at")
        or raw.get("first_seen")
        or raw.get("failed_since")
        or ""
    ).strip()
    severity = str(raw.get("severity") or "").strip().lower()
    scope = str(raw.get("scope") or "").strip()
    automation = str(raw.get("automation") or "").strip()
    if not any((kind, unit, job_id, error, action, severity, scope, automation)):
        return None
    return Finding(
        kind=kind or "finding",
        unit=unit,
        job_id=job_id,
        error=error.strip(),
        action=action,
        since=since,
        hit_count=_hit_count(raw),
        severity=severity,
        scope=scope,
        automation=automation,
    )


def _normalize_text(text: str) -> Finding | None:
    line = _unwrap_markdown(text)
    match = _LINE.match(line)
    if match is None:
        if DRIFT_UNIT in line:
            return Finding(
                kind="systemd_user_unit_failed",
                unit=DRIFT_UNIT,
                job_id="",
                error=line,
                action="",
                since="",
                hit_count=None,
            )
        return None
    ident = match.group("ident").strip()
    if not _ident_ok(match.group("kind"), ident):
        return None
    error, action = _error_and_action(match.group("rest"))
    unit, job_id = _split_ident(ident)
    return Finding(
        kind=match.group("kind"),
        unit=unit,
        job_id=job_id,
        error=error,
        action=action,
        since="",
        hit_count=None,
    )


def _unwrap_markdown(text: str) -> str:
    line = _BULLET.sub("", " ".join(text.split()))
    line = _BOLD_KIND.sub(r"\g<kind>", line, count=1)
    return _TICK_IDENT.sub(r"\1\2", line, count=1)


def _ident_ok(kind: str, ident: str) -> bool:
    if not ident or len(ident) > 160:
        return False
    if ident.endswith(_UNIT_SUFFIXES):
        return bool(_SAFE_UNIT.fullmatch(ident))
    if re.fullmatch(r"[0-9a-fA-F]{8,64}", ident):
        return True
    return "cron" in kind or "job" in kind


def _split_ident(ident: str) -> tuple[str, str]:
    if ident.endswith(_UNIT_SUFFIXES):
        return ident, ""
    return "", ident


def _split_action(text: str) -> tuple[str, str]:
    error, sep, action = text.partition("Action:")
    if not sep:
        return " ".join(text.split()), ""
    return " ".join(error.split()).rstrip("."), " ".join(action.split())


def _error_and_action(text: str) -> tuple[str, str]:
    """Prefer ``last error:``; otherwise keep the detail after the dash."""
    body, action = _split_action(text)
    body = _LEADING_MARK.sub("", body).strip()
    match = _LAST_ERROR.search(body)
    error = body[match.end() :].strip() if match else body
    return " ".join(error.split()).rstrip("."), action


def _hit_count(raw: dict[str, Any]) -> int | None:
    for key in ("hit_count", "hits", "hitCount"):
        if key not in raw:
            continue
        try:
            num = int(raw[key])
        except (TypeError, ValueError):
            return None
        return num if num >= 0 else None
    return None


def _findings_from_text(alert: dict[str, Any]) -> list[Finding | None]:
    found: list[Finding | None] = []
    for text in _prose_chunks(alert):
        parsed = _parse_json_blob(text)
        if isinstance(parsed, dict):
            found.extend(
                _normalize_item(item) for item in _finding_items(parsed.get("findings"))
            )
            continue
        if isinstance(parsed, list):
            found.extend(_normalize_item(item) for item in _finding_items(parsed))
            continue
        for line in _report_lines(text):
            found.append(_normalize_text(line))
    return found


def _heading_disposition(title: str) -> str:
    if _SKIP_HEADING.search(title):
        return "skip"
    if _KEEP_HEADING.search(title):
        return "keep"
    return "other"


def _report_lines(text: str) -> list[str]:
    """Finding bullets, skipping the report header and low-severity sections.

    Drift-check lines are kept from a skipped section so a paused autodeploy
    cannot hide ``hermes-deploy-drift.service``.
    """
    raw = [line.strip() for line in text.splitlines() if line.strip()]
    if not raw and text.strip():
        raw = [text.strip()]
    titles = [_HEADING.match(line).group(1) for line in raw if _HEADING.match(line)]
    only_keep = any(_heading_disposition(title) == "keep" for title in titles)
    section = "preamble"
    chosen: list[str] = []
    for line in raw:
        heading = _HEADING.match(line)
        if heading:
            section = _heading_disposition(heading.group(1))
            continue
        if _META_LINE.match(line):
            continue
        visible = section != "skip" and (not only_keep or section == "keep")
        if visible or DRIFT_UNIT in line:
            chosen.append(line)
    return chosen


def _prose_chunks(alert: dict[str, Any]) -> list[str]:
    chunks: list[str] = []
    for container in _containers(alert):
        for key in _PROSE_KEYS:
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                chunks.append(value)
    return chunks


def _parse_json_blob(text: str) -> Any:
    stripped = text.strip()
    if not stripped.startswith("{") and not stripped.startswith("["):
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return None


def _is_drift(finding: Finding) -> bool:
    return finding.unit == DRIFT_UNIT or finding.job_id == DRIFT_UNIT


def _safe_unit(unit: str) -> bool:
    return bool(_SAFE_UNIT.fullmatch(unit)) and unit.endswith(_UNIT_SUFFIXES)


def _reset_failed_decision(finding: Finding) -> str:
    unit = finding.unit
    if not _safe_unit(unit):
        return ""
    blob = f"{finding.kind} {finding.action} {finding.error}".lower()
    wants_reset = (
        finding.kind == "systemd_user_unit_failed"
        or "reset-failed" in blob
        or "reset/restart" in blob
    )
    if not wants_reset:
        return ""
    return f"OK to `systemctl --user reset-failed {unit}`?"


def _is_generic(offer: str) -> bool:
    text = " ".join(str(offer or "").lower().split())
    if not text:
        return True
    return any(snippet in text for snippet in _GENERIC_OFFERS)


def _one_line(text: str, limit: int) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1] + "…"


def _summary_lines(alert: dict[str, Any]) -> list[str]:
    summary = _one_line(
        redact(str(alert.get("summary") or alert.get("title") or "")),
        SUMMARY_LIMIT,
    )
    lines = [f"**Summary:** {summary}"] if summary else []
    detail = _fallback_detail(alert, summary)
    if detail:
        lines.append(f"**Detail:** {detail}")
    return lines


def _fallback_detail(alert: dict[str, Any], summary: str) -> str:
    parts: list[str] = []
    for text in _prose_chunks(alert):
        cleaned = _one_line(redact(text), DETAIL_LIMIT)
        if cleaned and cleaned != summary and cleaned not in parts:
            parts.append(cleaned)
    return _one_line(" ".join(parts), DETAIL_LIMIT)


def _format_finding(finding: Finding) -> str:
    kind = redact(finding.kind) or "finding"
    target = finding.unit or finding.job_id
    target_bit = f" `{redact(target)}`" if target else ""
    error = _one_line(redact(finding.error), ERROR_LIMIT)
    error_bit = f" — {error}" if error else ""
    extras: list[str] = []
    since = format_tpe(finding.since)
    if since:
        extras.append(f"since {since}")
    if finding.hit_count:
        noun = "hit" if finding.hit_count == 1 else "hits"
        extras.append(f"{finding.hit_count} {noun}")
    extra_bit = f" ({', '.join(extras)})" if extras else ""
    return f"- `{kind}`{target_bit}{error_bit}{extra_bit}"


def _latch_line(tried: Any, until: Any) -> str:
    tried_s = format_tpe(tried)
    until_s = format_tpe(until)
    if tried_s and until_s:
        return (
            f"Already tried once at {tried_s}; "
            f"not retrying automatically until {until_s}."
        )
    if tried_s:
        return f"Already tried once at {tried_s}; not retrying automatically."
    if until_s:
        return f"Not retrying automatically until {until_s}."
    return "Already tried once; not retrying automatically until the latch expires."
