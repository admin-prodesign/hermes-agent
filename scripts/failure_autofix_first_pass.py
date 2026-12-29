#!/usr/bin/env python3
"""First-pass auto-repair for pd-one / pd-neo failure-autofix.

Order (must not burn a model before script-first work):
1. Cheap admission reject (no_agent / below-severity / last-fix-still-green / latch)
2. Allowlist executor (zero model) + one verify
3. At most one thin direct-xAI call per signature cooldown (no Hermes tools)
4. Always silence the Hermes agent webhook path (__hermes_ignore__)

Queue workers call run_first_pass() and consume the structured result.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from failure_autofix_admission_gate import (
    cheap_reject,
    decide,
    record_verdict,
    should_page_recurrence,
)
from failure_autofix_allowlist import try_allowlist_repair
from failure_autofix_thin_llm import run_thin_llm

try:
    from scripts.failure_autofix_page import (
        append_admission_decision,
        evaluate_page_emit,
        critical_finding_keys,
        latch_times_from_state,
        normalize_condition_key,
        record_notified_critical_fingerprint,
        render_needs_decision_page,
        demote_warning_only_triage_failure,
    )
except ImportError:  # script next to the page module (~/.hermes/scripts copy)
    from failure_autofix_page import (
        append_admission_decision,
        evaluate_page_emit,
        critical_finding_keys,
        latch_times_from_state,
        normalize_condition_key,
        record_notified_critical_fingerprint,
        render_needs_decision_page,
        demote_warning_only_triage_failure,
    )
try:
    from scripts.hermes_release_paths import build_router_invocation, resolve_release_root
except ImportError:  # profile copy under ~/.hermes/scripts
    from hermes_release_paths import build_router_invocation, resolve_release_root

RECEIPT_PATH = Path(
    os.environ.get(
        "FAILURE_AUTOFIX_FIRST_PASS_RECEIPTS",
        "/home/prodesign/.hermes/state/failure-autofix-admission/first_pass.jsonl",
    )
)
NOTIFICATION_ROUTER = Path("/home/prodesign/.hermes/scripts/pd_one_notification_router.py")
HERMES_AGENT = Path(os.environ.get("HERMES_AGENT_DIR", "/home/prodesign/.hermes/runtime/current"))
NOTIFICATION_ROUTER_PYTHON = str(HERMES_AGENT / ".venv/bin/python")
ESCALATION_ROUTE = "pd_one_failure_escalations"


def _append_receipt(row: dict[str, Any]) -> None:
    try:
        RECEIPT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with RECEIPT_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    except Exception:
        pass


def _page_for(
    alert: dict[str, Any],
    *,
    reason: str,
    offer: str,
    signature: str,
    page_change=None,
) -> tuple[str, str]:
    """Build the needs-decision page and the one-line decision it asks."""
    tried, until = (None, None)
    if reason == "unresolvable_latched":
        tried, until = latch_times_from_state(signature)
    return render_needs_decision_page(
        alert,
        reason=reason,
        offer=offer,
        signature=signature,
        latch_tried_at=tried,
        latch_until=until,
        page_change=page_change,
    )


def _emit_latched_page(
    alert: dict[str, Any],
    *,
    reason: str,
    signature: str,
    now: float,
) -> dict[str, Any]:
    verdict = evaluate_page_emit(alert, signature, now=now)
    out: dict[str, Any] = {
        "notify": False,
        "offer": "",
        "notification_markdown": "",
        "page": {},
        "page_emit": verdict.reason,
        "fingerprint": verdict.fingerprint,
    }
    if not verdict.emit:
        append_admission_decision(
            {
                "ts": int(now),
                "signature": signature,
                "condition_key": normalize_condition_key(alert),
                "decision": verdict.reason,
                "fingerprint": verdict.fingerprint,
                "source": alert.get("source"),
            }
        )
        return out
    md, decision = _page_for(
        alert,
        reason=reason,
        offer="",
        signature=signature,
        page_change=verdict.change,
    )
    out["offer"] = decision
    out["notification_markdown"] = md
    if should_page_recurrence(alert, now=now):
        out["notify"] = True
        out["page"] = _maybe_page(alert, md)
        keys = critical_finding_keys(alert)
        record_notified_critical_fingerprint(
            normalize_condition_key(alert),
            verdict.fingerprint,
            critical_keys=keys,
            now=now,
        )
    return out


def router_send_argv(
    alert: dict[str, Any],
    markdown: str,
    *,
    config: Path | None = None,
    state_dir: Path | None = None,
) -> tuple[list[str], str | None]:
    """Argv and cwd for one escalation page.

    When a release checkout is installed, run its router (``python -m`` with that
    checkout as cwd) so ``pre_targets`` is honored. Otherwise log and exec the
    profile copy.
    """
    config_path = config or Path(
        os.environ.get(
            "PD_ONE_NOTIFICATION_ROUTES",
            "/home/prodesign/.hermes/config/notification-routes.json",
        )
    )
    state_path = state_dir or Path(
        os.environ.get(
            "PD_ONE_NOTIFICATION_STATE_DIR",
            "/home/prodesign/.hermes/state/notification-router",
        )
    )
    source = str(alert.get("source") or "unknown")
    run_id = str(alert.get("run_id") or int(time.time()))
    event_id = f"failure-autofix-page:{source}:{run_id}"[:180]
    title = f"Failure autofix needs decision: {source}"[:120]
    router_args = [
        "--config",
        str(config_path),
        "--state-dir",
        str(state_path),
        "send",
        "--route",
        ESCALATION_ROUTE,
        "--event-id",
        event_id,
        "--correlation-key",
        f"failure-autofix:{source}",
        "--severity",
        "error",
        "--title",
        title,
        "--body",
        markdown,
    ]
    return build_router_invocation(
        router_args,
        fallback_python=NOTIFICATION_ROUTER_PYTHON,
        fallback_script=NOTIFICATION_ROUTER,
    )


def _maybe_page(alert: dict[str, Any], markdown: str) -> dict[str, Any]:
    """Best-effort named-route page; never raises into the repair path."""
    event = str(alert.get("event_type") or "")
    if event.startswith("pd-neo."):
        return {"status": "skipped", "reason": "pd_neo_surface"}
    release = resolve_release_root()
    router_installed = Path(NOTIFICATION_ROUTER_PYTHON).is_file() or Path(NOTIFICATION_ROUTER).is_file()
    if release is None and not router_installed:
        return {"status": "skipped", "reason": "router_missing"}
    argv, cwd = router_send_argv(alert, markdown)
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        return {
            "status": "ok" if proc.returncode == 0 else "failed",
            "rc": proc.returncode,
            "stdout_tail": (proc.stdout or "")[-500:],
            "stderr_tail": (proc.stderr or "")[-500:],
        }
    except Exception as exc:
        return {"status": "failed", "error": type(exc).__name__}



def run_first_pass(
    alert: dict[str, Any],
    *,
    now: float | None = None,
    force: bool = False,
    thin_llm_fn=None,
    allowlist_fn=None,
) -> dict[str, Any]:
    """Execute script-first then optional thin LLM. Never invokes Hermes tools."""
    now = time.time() if now is None else now
    force = force or bool(alert.get("force_agent"))
    allowlist_fn = allowlist_fn or try_allowlist_repair
    thin_llm_fn = thin_llm_fn or run_thin_llm

    result: dict[str, Any] = {
        "path": "first_pass",
        "model_used": False,
        "hermes_agent": False,
        "ok": False,
        "outcome": "no_action",
        "reason": "",
        "offer": "",
        "notify": False,
        "admission": {},
        "allowlist": {},
        "thin_llm": {},
        "page": {},
    }

    # 1) Cheap reject that skips allowlist only for pure noise / below severity.
    # Latched signatures still get an allowlist attempt (zero model).
    if not force:
        failure_probe = cheap_reject(alert, now=now)
        if failure_probe and failure_probe.reason in {
            "no_agent_noise",
            "below_severity",
            "last_fix_still_green",
        }:
            result["admission"] = failure_probe.as_dict()
            result["reason"] = failure_probe.reason
            result["outcome"] = "no_action"
            _append_receipt({"ts": int(now), "source": alert.get("source"), **result})
            return result

    # 2) Allowlist first (zero model) — including when latched.
    allowlist = allowlist_fn(alert, force=force)
    result["allowlist"] = {
        "status": allowlist.get("status"),
        "target": allowlist.get("target"),
        "ok": allowlist.get("ok"),
        "offer": allowlist.get("offer") or "",
    }
    if allowlist.get("ok"):
        record_verdict(alert, "fixed", text=f"allowlist:{allowlist.get('target')}", now=now)
        result["ok"] = True
        result["outcome"] = "fixed"
        result["reason"] = f"allowlist repaired {allowlist.get('target')}"
        result["admission"] = {"invoke_agent": False, "reason": "allowlist_fixed"}
        _append_receipt({"ts": int(now), "source": alert.get("source"), **result})
        return result

    if allowlist.get("status") in {"repair_failed", "verify_failed"}:
        # Verify-once contract: stop, one concrete offer, no retry storm / no LLM burn.
        offer = str(allowlist.get("offer") or "")
        record_verdict(alert, "needs_input", text=offer, now=now)
        result["outcome"] = "needs_input"
        result["reason"] = str(allowlist.get("status"))
        result["notify"] = True
        md, decision = _page_for(
            alert, reason=result["reason"], offer=offer, signature=""
        )
        result["offer"] = decision
        result["notification_markdown"] = md
        # Record latch first (above); page at most once per recurrence cooldown.
        if should_page_recurrence(alert, now=now):
            result["page"] = _maybe_page(alert, md)
        else:
            # First latch page: should_page_recurrence returns True after setting last_page_at.
            # If it returned False (race), still attach markdown for queue worker notify.
            result["page"] = {"status": "deferred_to_queue_or_cooldown"}
        result["admission"] = {"invoke_agent": False, "reason": "allowlist_verify_stop"}
        _append_receipt({"ts": int(now), "source": alert.get("source"), **result})
        return result

    # 3) Latched / cooldown / holds — no model; maybe page recurrence.
    pre = cheap_reject(alert, now=now)
    if pre and pre.reason == "unresolvable_latched" and not force:
        result["admission"] = pre.as_dict()
        result["outcome"] = "unresolvable"
        result["reason"] = "unresolvable_latched"
        latched = _emit_latched_page(
            alert,
            reason=result["reason"],
            signature=pre.signature,
            now=now,
        )
        result["offer"] = latched["offer"]
        result["notify"] = latched["notify"]
        result["page"] = latched["page"]
        if latched.get("notification_markdown"):
            result["notification_markdown"] = latched["notification_markdown"]
        if not latched.get("notify") and latched.get("page_emit") in {
            "suppressed_unchanged",
            "suppressed_warning_only",
        }:
            result["page_suppressed"] = {
                "reason": latched["page_emit"],
                "fingerprint": latched.get("fingerprint", ""),
            }
            result["reason"] = latched["page_emit"]
        _append_receipt({"ts": int(now), "source": alert.get("source"), **result})
        return result

    admission = decide(alert, now=now, force=force)
    result["admission"] = admission.as_dict()
    if not admission.invoke_agent:
        result["reason"] = admission.reason
        result["outcome"] = "no_action"
        if admission.reason == "unresolvable_latched":
            latched = _emit_latched_page(
                alert,
                reason=admission.reason,
                signature=admission.signature,
                now=now,
            )
            result["offer"] = latched["offer"]
            result["notify"] = latched["notify"]
            result["page"] = latched["page"]
            if latched.get("notification_markdown"):
                result["notification_markdown"] = latched["notification_markdown"]
            if not latched.get("notify") and latched.get("page_emit") in {
                "suppressed_unchanged",
                "suppressed_warning_only",
            }:
                result["page_suppressed"] = {
                    "reason": latched["page_emit"],
                    "fingerprint": latched.get("fingerprint", ""),
                }
                result["reason"] = latched["page_emit"]
        _append_receipt({"ts": int(now), "source": alert.get("source"), **result})
        return result

    # 4) Thin direct xAI — fail closed (no Hermes agent / utility-agent backup).
    thin = thin_llm_fn(alert, allowlist_result=allowlist)
    result["thin_llm"] = {
        "outcome": thin.get("outcome"),
        "reason": thin.get("reason"),
        "offer": thin.get("offer"),
        "ok": thin.get("ok"),
        "path": thin.get("path"),
        "latency_ms": thin.get("latency_ms"),
    }
    result["model_used"] = True
    result["outcome"] = str(thin.get("outcome") or "triage_failed")
    result["reason"] = str(thin.get("reason") or "")
    result["offer"] = str(thin.get("offer") or "")
    result["ok"] = bool(thin.get("ok"))
    result["notify"] = bool(thin.get("notify"))
    record_verdict(
        alert,
        result["outcome"],
        text=result["reason"] + "\n" + result["offer"],
        now=now,
    )
    # Latch still records the raw triage_failed verdict above. Warning-only
    # batches then move to digest_only so they do not page Andy.
    demoted = demote_warning_only_triage_failure(
        alert,
        result,
        signature=str((result.get("admission") or {}).get("signature") or ""),
        digest_path=RECEIPT_PATH.with_name("triage_digest.jsonl"),
        now=now,
    )
    result["outcome"] = demoted["outcome"]
    result["notify"] = bool(demoted.get("notify"))
    if result["outcome"] == "digest_only" and not result["notify"]:
        result["page"] = {"status": "skipped", "reason": "digest_only_warning_batch"}
    if result["notify"]:
        md, decision = _page_for(
            alert,
            reason=result["reason"] or result["outcome"],
            offer=result["offer"],
            signature=str((result.get("admission") or {}).get("signature") or ""),
        )
        result["offer"] = decision
        result["notification_markdown"] = md
        result["page"] = _maybe_page(alert, md)
    _append_receipt({"ts": int(now), "source": alert.get("source"), **{k: result[k] for k in result if k != "thin_llm"}})
    return result


def run_first_pass_webhook(payload: dict[str, Any]) -> dict[str, Any]:
    """Webhook route script contract: always silence Hermes agent after first-pass."""
    result = run_first_pass(payload)
    return {
        "__hermes_ignore__": True,
        "admission": result.get("admission") or {},
        "first_pass": {
            "outcome": result.get("outcome"),
            "reason": result.get("reason"),
            "offer": result.get("offer"),
            "model_used": result.get("model_used"),
            "hermes_agent": False,
            "allowlist": result.get("allowlist"),
            "notify": result.get("notify"),
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--file", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--webhook", action="store_true", help="Emit webhook_transform JSON")
    args = ap.parse_args(argv)
    if args.file:
        payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
    else:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    if not isinstance(payload, dict):
        raise SystemExit("payload must be object")
    if args.force:
        payload = dict(payload)
        payload["force_agent"] = True
    # Webhook adapter feeds JSON on stdin with no --file (same contract as admission_gate).
    if args.webhook or (not sys.stdin.isatty() and not args.file):
        out = run_first_pass_webhook(payload)
        print(json.dumps(out, ensure_ascii=False))
        return 0
    result = run_first_pass(payload, force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result.get("ok") or result.get("outcome") == "no_action" else 1


if __name__ == "__main__":
    raise SystemExit(main())
