"""A draft the grant cannot cover must not become a ticket.

Reason codes match the executor: secret_store_write_not_in_grant,
deployment_not_in_grant, permission_change_not_in_grant,
live_home_change_not_in_grant. A negation is not a missing grant.
"""
from __future__ import annotations

import argparse
import types
from pathlib import Path

from tools.pd_one_ops import pd_one_safe_ops_part1 as part1
from tools.pd_one_ops.pd_one_approval_scope import draft_scope_refusal, under_scope_reasons

USER = "a" * 26
EMPTY = {
    "credential_changes_allowed": False,
    "deployment_allowed": False,
    "permission_changes_allowed": False,
    "allowed_write_targets": [],
}


def test_secret_store_and_public_static_reload_are_both_named():
    text = "Write the secret store and run a public-static reload."
    assert under_scope_reasons(text, EMPTY) == [
        "secret_store_write_not_in_grant",
        "deployment_not_in_grant",
    ]


def test_do_not_deploy_is_not_a_missing_grant():
    assert under_scope_reasons("Do not deploy. Create a sheet.", EMPTY) == []
    assert under_scope_reasons("This return message is not an external send.", EMPTY) == []


def test_allow_deployment_clears_only_the_deploy_reason():
    scope = {**EMPTY, "deployment_allowed": True}
    assert under_scope_reasons("Deploy the site.", scope) == []
    assert under_scope_reasons("Deploy the site and write the secret store.", scope) == [
        "secret_store_write_not_in_grant",
    ]


def test_permission_change_without_the_flag_is_named():
    assert under_scope_reasons("Make a permission change.", EMPTY) == [
        "permission_change_not_in_grant",
    ]
    granted = {**EMPTY, "permission_changes_allowed": True}
    assert under_scope_reasons("Make a permission change.", granted) == []


def test_live_home_write_outside_allowed_targets_is_named():
    text = "Update /home/prodesign/bin/tool."
    assert under_scope_reasons(text, EMPTY) == ["live_home_change_not_in_grant"]
    covered = {**EMPTY, "allowed_write_targets": ["/home/prodesign/bin"]}
    assert under_scope_reasons(text, covered) == []


def test_words_live_home_without_a_path_do_not_invent_a_reason():
    assert under_scope_reasons("Change the live home.", EMPTY) == []


def test_privileged_action_is_not_a_permission_change():
    assert under_scope_reasons("Need a privileged action", EMPTY) == []


def test_refusal_payload_matches_the_executor_contract():
    result = draft_scope_refusal(
        requested_action="Write the secret store and run a public-static reload.",
        capability_scope=EMPTY,
    )
    assert result["status"] == "blocked"
    assert result["ticket_id"] is None
    assert result["retry_allowed"] is False
    assert result["blocked_reasons"] == [
        "secret_store_write_not_in_grant",
        "deployment_not_in_grant",
    ]
    assert result["blocked_reason"] == (
        "blocked: grant does not cover requested work: "
        "secret_store_write_not_in_grant, deployment_not_in_grant"
    )
    assert result["employee_visible_summary"]
    assert result["employee_message"] == result["andy_message"] == result["employee_visible_summary"]
    assert result["safety"]["no_ticket_created"] is True
    assert result["safety"]["no_ledger_write"] is True


def test_grant_flag_can_cover_what_the_scope_does_not():
    assert under_scope_reasons(
        "Write the secret store.",
        EMPTY,
        {"credential_changes_allowed": True},
    ) == []


def _args(action, *, allow_deployment=False, allowed_write_targets=None):
    return argparse.Namespace(
        requester_user_id=USER,
        requester_label="Ivy",
        origin_channel_id="b" * 26,
        origin_channel_name="IT Work",
        origin_root_id="c" * 26,
        origin_post_id="d" * 26,
        admin_channel_id="e" * 26,
        request_type="generic_handoff_v1",
        requested_action=action,
        requested_scope=None,
        risk_summary=None,
        acceptance_criteria=None,
        required_capabilities=None,
        allowed_document_ids=None,
        allowed_write_targets=allowed_write_targets,
        unresolved_assumptions=None,
        request_original=None,
        request_english=None,
        idempotency_key="scope",
        allow_deployment=allow_deployment,
        dry_run=False,
        business_goal="Unblock the channel's own sheet",
        data_boundaries="Only the sheet named in this channel. No payroll and no other files.",
        read_vs_write="write",
        expiry=None,
        owner=None,
        destination=None,
    )


def _install(monkeypatch, captured, *, ledger_called):
    class Ledger:
        def create_draft(self, context, idempotency_key=None):
            ledger_called.append("create")
            return {"ticket_id": "PDAPP-20261201-AAAA1111", "status": "needs_employee_confirmation"}

        def validate_readiness(self, ticket_id, fields, validator=None):
            return {"ticket_id": ticket_id, "status": "needs_employee_confirmation", "implementation_plan": {}}

        def confirm_draft(self, ticket_id, employee_confirmation_post_id=None):
            return {"ticket_id": ticket_id}

    class Notify:
        def notify_ticket(self, ledger, ticket_id, admin_channel_id=None, dry_run=False):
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


def test_cmd_does_not_open_a_ticket_the_grant_cannot_run(monkeypatch):
    captured: dict = {}
    called: list[str] = []
    _install(monkeypatch, captured, ledger_called=called)
    part1.cmd_admin_approval_request(
        _args("Write the secret store and run a public-static reload.")
    )
    assert called == []
    assert captured["status"] == "blocked"
    assert captured["ticket_id"] is None
    assert captured["blocked_reasons"] == [
        "secret_store_write_not_in_grant",
        "deployment_not_in_grant",
    ]


def test_cmd_allow_deployment_still_tickets_a_deploy_only_action(monkeypatch):
    captured: dict = {}
    called: list[str] = []
    _install(monkeypatch, captured, ledger_called=called)
    part1.cmd_admin_approval_request(_args("Deploy the site.", allow_deployment=True))
    assert called == ["create"]
    assert captured["status"] == "sent"
    assert captured["ticket_id"] == "PDAPP-20261201-AAAA1111"


def test_cmd_do_not_deploy_still_opens_a_ticket(monkeypatch):
    captured: dict = {}
    called: list[str] = []
    _install(monkeypatch, captured, ledger_called=called)
    part1.cmd_admin_approval_request(_args("Do not deploy. Create a sheet."))
    assert called == ["create"]
    assert captured["status"] == "sent"
