"""A plain Andy reply in the bound thread is the decision.

The explicit admin: approve command still works. Prose outside that thread,
a question, two tickets, or a negated approval does not record a decision.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

PD_ONE_OPS = Path(__file__).resolve().parents[3] / "tools" / "pd_one_ops"
ANDY = "a" * 26
ADMIN = "e" * 26
ORIGIN = "b" * 26
ROOT = "c" * 26
POST = "d" * 26
TICKET = "PDAPP-20261201-ABCDEFGH"
OTHER = "PDAPP-20261201-ZZZZZZZZ"


@pytest.fixture
def listener(monkeypatch):
    monkeypatch.syspath_prepend(str(PD_ONE_OPS))
    if "admin_approval_tickets" not in sys.modules:
        stub = types.ModuleType("admin_approval_tickets")
        stub.ApprovalLedger, stub.DEFAULT_LEDGER_PATH, stub.InvalidTransition = object, "", Exception
        monkeypatch.setitem(sys.modules, "admin_approval_tickets", stub)
    from tools.pd_one_ops import pd_one_admin_approval_listener

    return pd_one_admin_approval_listener


class _Ledger:
    def __init__(self, tickets):
        self.tickets = list(tickets)
        self.events = []

    def list_open(self):
        return list(self.tickets)

    def get(self, ticket_id):
        for ticket in self.tickets:
            if ticket["ticket_id"] == ticket_id:
                return ticket
        raise KeyError(ticket_id)

    def read_events(self):
        return list(self.events)


def _ticket(**overrides):
    ticket = {
        "ticket_id": TICKET,
        "status": "pending",
        "approval_route": "portal",
        "origin_channel_id": ORIGIN,
        "origin_root_id": ROOT,
        "origin_post_id": ROOT,
        "admin_channel_id": ADMIN,
        "admin_root_id": ROOT,
    }
    ticket.update(overrides)
    return ticket


def _event(message, **overrides):
    event = {
        "provider": "mattermost",
        "user_id": ANDY,
        "channel_id": ORIGIN,
        "root_id": ROOT,
        "post_id": POST,
        "message": message,
        "edited": False,
        "deleted": False,
    }
    event.update(overrides)
    return event


def _validate(listener, message, tickets=None, **event_overrides):
    ledger = _Ledger(tickets if tickets is not None else [_ticket()])
    return listener.validate_event(
        ledger,
        _event(message, **event_overrides),
        andy_user_id=ANDY,
        admin_channel_id=ADMIN,
    )


def test_prose_in_the_bound_origin_thread_is_approval(listener):
    result = _validate(listener, "Approved. Also add the date column.")
    assert result["ok"] is True
    assert result["decision"] == "approved"
    assert result["ticket_id"] == TICKET
    assert "date column" in result["instructions"]


def test_bare_approved_works_on_a_portal_routed_origin_thread(listener):
    result = _validate(listener, "approved")
    assert result["ok"] is True
    assert result["decision"] == "approved"
    assert result["ticket_id"] == TICKET


def test_a_question_is_not_a_decision(listener):
    result = _validate(listener, "Can you approve this?")
    assert result["ok"] is False
    assert result["reason"] == "no_strict_decision"


def test_prose_outside_the_bound_thread_is_not_a_decision(listener):
    result = _validate(
        listener,
        "Approved. Also add the date column.",
        channel_id="f" * 26,
        root_id="9" * 26,
    )
    assert result["ok"] is False
    assert result["reason"] == "ambiguous_or_unbound_bare_decision"


def test_two_pending_tickets_do_not_guess(listener):
    tickets = [_ticket(), _ticket(ticket_id=OTHER)]
    result = _validate(listener, "Approved. Also add the date column.", tickets=tickets)
    assert result["ok"] is False
    assert result["reason"] == "ambiguous_or_unbound_bare_decision"


def test_negated_approval_is_a_rejection(listener):
    result = _validate(listener, "do not approve this")
    assert result["ok"] is True
    assert result["decision"] == "rejected"


def test_explicit_command_for_another_handle_stays_rejected(listener):
    result = _validate(listener, f"approve {TICKET} @someone_else")
    assert result["ok"] is False
    assert result["reason"] == "no_strict_decision"


def test_edited_prose_is_not_a_decision(listener):
    result = _validate(listener, "Approved. Also add the date column.", edited=True)
    assert result["ok"] is False
    assert result["reason"] == "edited_message_without_existing_decision"


def test_explicit_admin_approve_still_works(listener):
    result = _validate(listener, f"admin: approve {TICKET}")
    assert result["ok"] is True
    assert result["decision"] == "approved"
    assert result["ticket_id"] == TICKET


@pytest.mark.parametrize(
    "message",
    ["go ahead", "lgtm", "do it", "核准，並加上日期欄"],
)
def test_approval_cues_in_the_bound_thread(listener, message):
    result = _validate(listener, message)
    assert result["ok"] is True
    assert result["decision"] == "approved"
