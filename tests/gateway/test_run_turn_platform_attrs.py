"""Regression: ``gateway.run_turn`` must not reference retired ``Platform`` enum members by name.

House merge #120 kept ``Platform.FEISHU`` after v0.23.6 moved Feishu to a plugin and dropped the
core enum member, which broke every turn at import/eval time with ``AttributeError``.
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from gateway.config import Platform
from gateway.session import SessionSource


_PLATFORM_ATTR_RE = re.compile(r"\bPlatform\.([A-Z][A-Z0-9_]*)\b")


def _platform_attrs_in_run_turn() -> set[str]:
    path = Path(__file__).resolve().parents[2] / "gateway" / "run_turn.py"
    text = path.read_text(encoding="utf-8")
    return set(_PLATFORM_ATTR_RE.findall(text))


def test_run_turn_platform_attrs_exist_on_enum():
    """Every ``Platform.NAME`` in run_turn.py is a declared ``Platform`` member (not a retired plugin platform)."""
    missing = [
        name for name in sorted(_platform_attrs_in_run_turn())
        if name not in Platform.__members__
    ]
    assert missing == [], f"run_turn.py references missing Platform members: {missing}"


def test_run_agent_progress_threading_uses_reply_anchor_trait_not_feishu_enum():
    """Progress status metadata follows ``thread_reply_anchor`` instead of ``Platform.FEISHU``."""
    from gateway.run_turn import GatewayTurnMixin

    mixin = GatewayTurnMixin()
    mixin._delivery_adapter_for = MagicMock(return_value=None)
    mixin._thread_metadata_for_progress = MagicMock(return_value={"thread_id": "t-progress"})

    feishu = Platform._add_pseudo_member("feishu")
    source = SessionSource(platform=feishu, chat_id="oc1", chat_type="group", thread_id="thr1")

    progress_metadata, reply_to, status_meta = mixin._run_agent_progress_threading(
        source, "msg-trigger", _native_slack_task_cards=False,
    )
    assert progress_metadata is not None
    # Without a loaded feishu plugin entry, registered_trait(thread_reply_anchor) is false.
    assert reply_to is None
    assert status_meta == {"thread_id": "t-progress"}
    assert mixin._thread_metadata_for_progress.call_count >= 1