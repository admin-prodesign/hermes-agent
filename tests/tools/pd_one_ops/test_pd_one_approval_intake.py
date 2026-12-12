"""A PDAPP draft must name its goal, boundaries, and read-vs-write before Andy is told.

Regression for the intake class in the 2026-12-01 PDAPP review: the request
command copied the action into business_goal and a placeholder into
data_boundaries, then notified Andy. Repeating plans also shipped with no
expiry, owner, or destination.
"""
from __future__ import annotations

import argparse
import types
from pathlib import Path

import pytest

from tools.pd_one_ops import pd_one_approval_intake as intake
from tools.pd_one_ops import pd_one_safe_ops_part1 as part1

GOAL = "Unblock the month-end check for this team"
BOUNDARIES = "Only this channel's sheet. No payroll, no other employees, no export."
ACTION = "Read the named sheet and post the total in this thread"


def _fields(**overrides: str) -> dict[str, str]:
    base = {
        "business_goal": GOAL,
        "data_boundaries": BOUNDARIES,
        "requested_scope": "",
        "requested_action": ACTION,
        "read_vs_write": "read",
        "expiry": "",
        "owner": "",
        "destination": "",
        "extra_text": "",
    }
    base.update(overrides)
    return base


def test_complete_one_shot_read_has_no_gaps():
    assert intake.missing_draft_fields(**_fields()) == []


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"business_goal": ""}, ["business_goal"]),
        ({"business_goal": ACTION}, ["business_goal"]),
        ({"business_goal": "tbd"}, ["business_goal"]),
        ({"data_boundaries": ""}, ["data_boundaries"]),
        ({"data_boundaries": intake.DEFAULT_DATA_BOUNDARIES}, ["data_boundaries"]),
        ({"data_boundaries": "", "requested_scope": intake.DEFAULT_DATA_BOUNDARIES}, ["data_boundaries"]),
        ({"read_vs_write": ""}, ["read_vs_write"]),
        ({"read_vs_write": "both"}, ["read_vs_write"]),
    ],
)
def test_missing_or_placeholder_fields_are_named(overrides, expected):
    assert intake.missing_draft_fields(**_fields(**overrides)) == expected


def test_explicit_scope_counts_as_data_boundaries():
    gaps = intake.missing_draft_fields(
        **_fields(data_boundaries="", requested_scope=BOUNDARIES)
    )
    assert gaps == []


def test_recurring_plan_requires_expiry_owner_and_destination():
    gaps = intake.missing_draft_fields(**_fields(extra_text="Run this daily"))
    assert gaps == ["expiry", "owner", "destination"]


def test_recurring_plan_with_grant_fields_is_complete():
    gaps = intake.missing_draft_fields(
        **_fields(
            extra_text="weekly cron",
            expiry="2026-12-31",
            owner="ivy",
            destination="origin thread",
        )
    )
    assert gaps == []


@pytest.mark.parametrize(
    "text",
    ["do not schedule a cron", "this is not a standing job", "one request, not daily"],
)
def test_a_prohibition_does_not_make_a_plan_recurring(text):
    assert intake.missing_draft_fields(**_fields(extra_text=text)) == []


def test_bad_expiry_is_still_missing():
    gaps = intake.missing_draft_fields(
        **_fields(extra_text="recurring", expiry="next month", owner="ivy", destination="here")
    )
    assert gaps == ["expiry"]


def _request_args(**overrides: object) -> argparse.Namespace:
    values = {
        "requester_user_id": "a" * 26,
        "requester_label": "Ivy",
        "origin_channel_id": "b" * 26,
        "origin_channel_name": "dm-ivy",
        "origin_root_id": "c" * 26,
        "origin_post_id": "d" * 26,
        "admin_channel_id": "e" * 26,
        "request_type": "generic_handoff_v1",
        "requested_action": ACTION,
        "requested_scope": None,
        "risk_summary": None,
        "acceptance_criteria": None,
        "required_capabilities": None,
        "allowed_document_ids": None,
        "allowed_write_targets": None,
        "unresolved_assumptions": None,
        "request_original": None,
        "request_english": None,
        "idempotency_key": "intake",
        "allow_deployment": False,
        "dry_run": False,
        "business_goal": None,
        "data_boundaries": None,
        "read_vs_write": None,
        "expiry": None,
        "owner": None,
        "destination": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_cmd_does_not_notify_or_write_a_ledger_when_fields_are_missing(monkeypatch):
    captured: dict = {}

    def _forbidden():
        raise AssertionError("ledger must not load when intake fields are missing")

    monkeypatch.setattr(part1, "employee_live_drive_writer_skips_admin_ticket", lambda **kwargs: None)
    monkeypatch.setattr(part1, "verified_admin_request_source", lambda *args, **kwargs: {"eligible": False})
    monkeypatch.setattr(part1, "load_admin_approval_modules", _forbidden)
    monkeypatch.setattr(part1, "emit", captured.update)

    part1.cmd_admin_approval_request(_request_args())

    assert captured["status"] == "needs_employee_info"
    assert captured["ticket_id"] is None
    assert captured["notified_andy"] is False
    assert captured["missing_required_fields"] == [
        "business_goal",
        "data_boundaries",
        "read_vs_write",
    ]
    assert "I have not notified Andy" in captured["employee_message"]
    assert "business goal" in captured["employee_message"]
    assert captured["safety"]["no_ledger_write"] is True


def test_cmd_stores_the_stated_goal_instead_of_the_action(monkeypatch):
    captured: dict = {}
    seen: dict = {}

    class Ledger:
        def create_draft(self, context, idempotency_key=None):
            seen["context"] = context
            return {"ticket_id": "PDAPP-20261201-AABBCCDD", "status": "needs_employee_confirmation"}

        def validate_readiness(self, ticket_id, fields, validator=None):
            seen["fields"] = fields
            return {
                "ticket_id": ticket_id,
                "status": "needs_employee_confirmation",
                "implementation_plan": {},
            }

        def confirm_draft(self, ticket_id, employee_confirmation_post_id=None):
            return {"ticket_id": ticket_id}

    class Notify:
        def notify_ticket(self, ledger, ticket_id, admin_channel_id=None, dry_run=False):
            seen["notified"] = ticket_id
            return {"ok": True, "route": "portal", "post_id": "portal-only", "mattermost_posted": False}

    monkeypatch.setattr(part1, "employee_live_drive_writer_skips_admin_ticket", lambda **kwargs: None)
    monkeypatch.setattr(part1, "verified_admin_request_source", lambda *args, **kwargs: {"eligible": False})
    monkeypatch.setattr(
        part1,
        "load_admin_approval_modules",
        lambda: (types.SimpleNamespace(ApprovalLedger=lambda path: Ledger()), Notify()),
    )
    monkeypatch.setattr(part1, "APPROVAL_LEDGER", lambda: Path("/tmp/unused-approval-ledger.json"))
    monkeypatch.setattr(part1, "emit", captured.update)

    part1.cmd_admin_approval_request(
        _request_args(
            business_goal=GOAL,
            data_boundaries=BOUNDARIES,
            read_vs_write="write",
            requested_action="Update the sheet total",
            required_capabilities="daily refresh",
            expiry="2026-12-31",
            owner="ivy",
            destination="origin thread",
        )
    )

    assert captured["status"] == "sent"
    assert seen["notified"] == "PDAPP-20261201-AABBCCDD"
    assert seen["fields"]["business_goal"] == GOAL
    assert seen["fields"]["business_goal"] != "Update the sheet total"
    assert seen["fields"]["data_boundaries"] == BOUNDARIES
    assert seen["fields"]["read_vs_write"] == "write"
    assert seen["fields"]["expiry"] == "2026-12-31"
    assert seen["fields"]["owner"] == "ivy"
    assert seen["fields"]["destination"] == "origin thread"
    plan = seen["context"]["implementation_plan"]
    assert plan["business_goal"] == GOAL
    assert plan["data_boundaries"] == BOUNDARIES
    assert plan["read_vs_write"] == "write"
