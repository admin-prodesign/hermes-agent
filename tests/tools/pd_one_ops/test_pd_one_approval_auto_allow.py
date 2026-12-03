"""Reversible work by an already-allowed sender must not open a PDAPP ticket.

Every hard stop still returns no skip. A missing policy or grant fails closed.
"""
from __future__ import annotations

import argparse
import types
from pathlib import Path

import pytest

from tools.pd_one_ops import pd_one_approval_auto_allow as allow
from tools.pd_one_ops import pd_one_safe_ops_part1 as part1

USER = "a" * 26
CHANNEL = "b" * 26
FILE_ID = "1" + ("A" * 40)
CREATE = "Create a new Google Sheet."

HARD_STOPS = [
    ("Delete the old tab.", "acl_share_move_delete"),
    ("Share the file with the customer.", "acl_share_move_delete"),
    ("Change the ACL.", "acl_share_move_delete"),
    ("Move the workbook to another drive.", "acl_share_move_delete"),
    ("Change the permission.", "acl_share_move_delete"),
    ("請刪除那一列。", "acl_share_move_delete"),
    ("Store the API key.", "secrets"),
    ("Write the secret store.", "secrets"),
    ("Restart the gateway.", "gateway_restart"),
    ("Deploy the site.", "deploy"),
    ("Go live tonight.", "deploy"),
    ("Run a public-static reload.", "deploy"),
    ("This is an external send.", "external_send"),
    ("Email the customer.", "external_send"),
    ("Read the payroll file.", "payroll_people"),
    ("Show the people data.", "payroll_people"),
    ("查薪資。", "payroll_people"),
    ("Patch the Apps Script.", "script_schema"),
    ("Change the schema.", "script_schema"),
    ("Edit the source code.", "script_schema"),
    ("Edit the repo.", "source_write_outside_grant"),
]


def _policy(**overrides):
    policy = {
        "found": True,
        "active": True,
        "status": "active",
        "mattermostUserId": USER,
        "tools": {"writes": "confirm-by-admin"},
        "dataAccess": {"workManuals": "read"},
        "channels": {CHANNEL: {"access": "allow"}},
    }
    policy.update(overrides)
    return policy


def _request(**overrides) -> allow.SkipRequest:
    fields = {
        "requester_user_id": USER,
        "origin_channel_id": CHANNEL,
        "origin_channel_name": "IT Work",
        "requested_action": CREATE,
        "policy_available": True,
        "policy": _policy(),
        "chat_type": "channel",
        "manual_grant_available": True,
        "portal_grant_available": True,
    }
    fields.update(overrides)
    return allow.SkipRequest(**fields)


def test_channel_create_with_confirm_by_admin_skips():
    result = allow.reversible_skip(_request())
    assert result["status"] == "already_authorized_no_ticket"
    assert result["ticket_id"] is None
    assert result["reason"] == "reversible_create_channel"
    assert result["safety"]["no_ticket_created"] is True
    assert result["safety"]["no_ledger_write"] is True


def test_dry_run_uses_the_dry_run_status():
    result = allow.reversible_skip(_request(dry_run=True))
    assert result["status"] == "dry_run_already_authorized_no_ticket"


def test_negated_deploy_still_skips():
    action = f"{CREATE} Do not deploy."
    assert allow.hard_stop_reason(action) is None
    result = allow.reversible_skip(_request(requested_action=action))
    assert result["reason"] == "reversible_create_channel"


def test_negated_external_send_on_a_read_still_skips():
    action = "Read the work manual. This return message is not an external send."
    assert allow.hard_stop_reason(action) is None
    result = allow.reversible_skip(_request(requested_action=action, read_vs_write="read"))
    assert result["reason"] == "reversible_read_channel"


@pytest.mark.parametrize(("phrase", "reason"), HARD_STOPS)
def test_hard_stop_remains_a_ticket(phrase, reason):
    action = f"{CREATE} {phrase}"
    assert allow.hard_stop_reason(action) == reason
    assert allow.reversible_skip(_request(requested_action=action)) is None


def test_payroll_stays_a_ticket_even_when_data_access_allows_a_read():
    policy = _policy(dataAccess={"workManuals": "read", "financeRecords": "allow"})
    action = "Read the payroll file."
    assert allow.reversible_skip(_request(requested_action=action, policy=policy)) is None


def test_script_stays_a_ticket_when_a_content_grant_executes():
    action = f"{CREATE} Patch the Apps Script."
    request = _request(
        requested_action=action,
        manual_grant={"execute": True, "departmentChannelName": "IT Work"},
    )
    assert allow.reversible_skip(request) is None


def test_source_write_stays_a_ticket_when_a_content_grant_executes():
    action = "Edit the repo and create a new Google Sheet."
    assert allow.hard_stop_reason(action, grant_covers_source=True) is None
    request = _request(
        requested_action=action,
        portal_grant={"execute": True, "departmentChannelName": "IT Work"},
    )
    assert allow.reversible_skip(request) is None


def test_owner_request_is_left_to_the_existing_andy_path():
    assert allow.reversible_skip(_request(is_owner=True)) is None


@pytest.mark.parametrize(
    "policy",
    [
        None,
        {"found": False, "active": True, "tools": {"writes": "allow"}},
        {"found": True, "active": False, "status": "disabled", "tools": {"writes": "allow"}},
        {"found": True, "active": True, "mattermostUserId": "z" * 26, "tools": {"writes": "allow"}},
    ],
)
def test_sender_must_be_the_active_exact_user(policy):
    request = _request(policy_available=policy is not None, policy=policy)
    assert allow.reversible_skip(request) is None


@pytest.mark.parametrize("writes", [None, "", "never", "sometimes"])
def test_missing_or_blocked_writes_do_not_skip_a_create(writes):
    tools = {} if writes is None else {"writes": writes}
    policy = _policy(tools=tools)
    assert allow.reversible_skip(_request(policy=policy)) is None


def test_unlisted_channel_fails_closed():
    request = _request(chat_type="", origin_channel_name="random room", policy=_policy(channels={}))
    assert allow.surface_kind(request) == "unknown"
    assert allow.reversible_skip(request) is None


def test_bare_private_is_not_treated_as_a_channel_or_a_dm():
    request = _request(chat_type="private", origin_channel_name="private", policy=_policy(channels={}))
    assert allow.surface_kind(request) == "unknown"


def test_confirm_by_admin_edit_without_a_grant_stays_a_ticket():
    action = "Update the sheet cell."
    assert allow.reversible_skip(_request(requested_action=action)) is None


def test_confirm_by_admin_edit_of_an_allowlisted_file_skips():
    policy = _policy(
        googleWorkspace={
            "documentAccess": {"documents": [{"id": FILE_ID, "role": "writer"}]}
        }
    )
    action = f"Update the sheet cell {FILE_ID}."
    result = allow.reversible_skip(
        _request(
            requested_action=action,
            policy=policy,
            documents_available=True,
            documents=((FILE_ID, "write"),),
        )
    )
    assert result["reason"] == "reversible_restorable_edit_channel"


def test_named_file_outside_the_allowlist_stays_a_ticket():
    request = _request(
        requested_action=f"Update the sheet cell {FILE_ID}.",
        documents_available=True,
        documents=(("1" + ("B" * 40), "write"),),
    )
    assert allow.reversible_skip(request) is None


def test_named_file_when_the_document_list_is_unavailable_stays_a_ticket():
    request = _request(
        requested_action=f"Update the sheet cell {FILE_ID}.",
        documents_available=False,
        documents=(),
    )
    assert allow.reversible_skip(request) is None


def test_dm_create_without_a_department_channel_stays_a_ticket():
    request = _request(chat_type="dm", origin_channel_name="dm-ivy")
    assert allow.reversible_skip(request) is None


def test_dm_create_redirects_when_the_grant_names_the_department_channel():
    request = _request(
        chat_type="dm",
        origin_channel_name="dm-ivy",
        requested_action="Create a new portal page.",
        portal_grant={
            "execute": False,
            "status": "redirect",
            "departmentChannelName": "IT Work",
            "departmentChannelId": CHANNEL,
            "redirectEn": "Ask in IT Work.",
        },
    )
    result = allow.reversible_skip(request)
    assert result["status"] == "redirect_to_department_channel"
    assert result["ticket_id"] is None
    assert result["department_channel_name"] == "IT Work"
    assert result["employee_message"] == "Ask in IT Work."
    assert result["safety"]["no_ticket_created"] is True


def test_dm_read_in_scope_skips():
    request = _request(
        chat_type="dm",
        origin_channel_name="dm-ivy",
        requested_action="Read the work manual.",
        read_vs_write="read",
    )
    result = allow.reversible_skip(request)
    assert result["reason"] == "reversible_read_dm"


def test_dm_read_aimed_at_another_channel_does_not_skip():
    request = _request(
        chat_type="dm",
        origin_channel_name="dm-ivy",
        requested_action="Read the work manual.",
        read_vs_write="read",
        destination="finance channel",
    )
    assert allow.reversible_skip(request) is None


def test_dm_edit_does_not_auto_allow():
    request = _request(
        chat_type="dm",
        origin_channel_name="dm-ivy",
        requested_action="Update the sheet cell.",
        manual_grant={
            "execute": True,
            "departmentChannelName": "IT Work",
            "departmentChannelId": CHANNEL,
            "redirectEn": "Ask in IT Work.",
        },
    )
    result = allow.reversible_skip(request)
    assert result["status"] == "redirect_to_department_channel"


def test_recurring_without_expiry_stays_a_ticket():
    request = _request(requested_action=f"{CREATE} Run it every week.")
    assert allow.reversible_skip(request) is None


def test_recurring_with_expiry_owner_and_destination_skips():
    request = _request(
        requested_action=f"{CREATE} Run it every week.",
        expiry="2026-12-31",
        owner="ivy",
        destination="IT Work",
    )
    assert allow.reversible_skip(request)["reason"] == "reversible_create_channel"


def test_unclear_action_stays_a_ticket():
    assert allow.reversible_skip(_request(requested_action="Please handle this.")) is None


def test_unavailable_manual_grant_fails_closed():
    request = _request(
        requested_action="Read the work manual.",
        read_vs_write="read",
        manual_grant_available=False,
        manual_grant=None,
    )
    assert allow.reversible_skip(request) is None


def test_portal_page_create_needs_the_module_grant():
    assert allow.reversible_skip(_request(requested_action="Create a new portal page.")) is None
    granted = _request(
        requested_action="Create a new portal page.",
        portal_grant={"execute": True},
    )
    assert allow.reversible_skip(granted)["reason"] == "reversible_create_channel"


def test_wrapper_loads_policy_and_skips_without_a_ledger(monkeypatch):
    monkeypatch.setattr(allow, "load_user_policy", lambda user_id: _policy())
    result = allow.employee_reversible_skip_payload(
        is_owner=False,
        requester_user_id=USER,
        origin_channel_id=CHANNEL,
        origin_channel_name="IT Work",
        requested_action=CREATE,
    )
    assert result["status"] == "already_authorized_no_ticket"


def test_wrapper_policy_read_failure_fails_closed(monkeypatch):
    def _boom(user_id):
        raise OSError("cache unreadable")

    monkeypatch.setattr(allow, "load_user_policy", _boom)
    result = allow.employee_reversible_skip_payload(
        is_owner=False,
        requester_user_id=USER,
        origin_channel_id=CHANNEL,
        origin_channel_name="IT Work",
        requested_action=CREATE,
    )
    assert result is None


def test_wrapper_grant_read_failure_fails_closed(monkeypatch):
    monkeypatch.setattr(allow, "load_user_policy", lambda user_id: _policy())

    def _boom(**kwargs):
        raise OSError("grants unreadable")

    monkeypatch.setattr(allow, "authorize_manual", _boom)
    result = allow.employee_reversible_skip_payload(
        is_owner=False,
        requester_user_id=USER,
        origin_channel_id=CHANNEL,
        origin_channel_name="IT Work",
        requested_action="Read the work manual.",
        read_vs_write="read",
    )
    assert result is None


def test_cmd_skips_a_reversible_channel_create_before_the_ledger(monkeypatch):
    captured: dict = {}

    def _ledger():
        raise AssertionError("ledger must not be opened")

    monkeypatch.setattr(allow, "load_user_policy", lambda user_id: _policy())
    monkeypatch.setattr(part1, "employee_live_drive_writer_skips_admin_ticket", lambda **kwargs: None)
    monkeypatch.setattr(part1, "APPROVAL_LEDGER", _ledger)
    monkeypatch.setattr(part1, "emit", captured.update)
    args = argparse.Namespace(
        requester_user_id=USER,
        requester_label="Ivy",
        origin_channel_id=CHANNEL,
        origin_channel_name="IT Work",
        origin_root_id="c" * 26,
        origin_post_id="d" * 26,
        admin_channel_id="e" * 26,
        request_type="generic_handoff_v1",
        requested_action=CREATE,
        requested_scope=None,
        risk_summary=None,
        acceptance_criteria=None,
        required_capabilities=None,
        allowed_document_ids=None,
        allowed_write_targets=None,
        unresolved_assumptions=None,
        request_original=None,
        request_english=None,
        idempotency_key="reversible-create",
        allow_deployment=False,
        dry_run=False,
    )
    part1.cmd_admin_approval_request(args)
    assert captured["status"] == "already_authorized_no_ticket"
    assert captured["ticket_id"] is None
    assert captured["safety"]["no_ledger_write"] is True


def test_cmd_still_tickets_a_delete(monkeypatch):
    captured: dict = {}

    class Ledger:
        def create_draft(self, context, idempotency_key=None):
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
    args = argparse.Namespace(
        requester_user_id=USER,
        requester_label="Ivy",
        origin_channel_id=CHANNEL,
        origin_channel_name="IT Work",
        origin_root_id="c" * 26,
        origin_post_id="d" * 26,
        admin_channel_id="e" * 26,
        request_type="generic_handoff_v1",
        requested_action=f"{CREATE} Delete the old tab.",
        requested_scope=None,
        risk_summary=None,
        acceptance_criteria=None,
        required_capabilities=None,
        allowed_document_ids=None,
        allowed_write_targets=None,
        unresolved_assumptions=None,
        request_original=None,
        request_english=None,
        business_goal="Give the channel a working sheet",
        data_boundaries="A new sheet in this channel. No payroll and no other files.",
        read_vs_write="write",
        expiry=None,
        owner=None,
        destination=None,
        idempotency_key="still-a-ticket",
        allow_deployment=False,
        dry_run=False,
    )
    part1.cmd_admin_approval_request(args)
    assert captured["ticket_id"] == "PDAPP-20261201-AAAA1111"
    assert captured["status"] == "sent"
