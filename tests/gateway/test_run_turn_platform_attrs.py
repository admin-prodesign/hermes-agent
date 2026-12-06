"""Regression: production trees must not reference retired ``Platform`` enum members by name.

House merge #120 kept ``Platform.FEISHU`` after v0.23.6 moved Feishu to a plugin and dropped the
core enum member, which broke every turn at import/eval time with ``AttributeError``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from gateway.config import Platform
from gateway.run_turn import GatewayTurnMixin
from gateway.session import SessionSource
from scripts.ci.scan_platform_enum_attrs import extract_platform_members, scan_platform_enum_attrs

REPO = Path(__file__).resolve().parents[2]


def test_ast_platform_members_match_runtime_enum():
    assert extract_platform_members(REPO) == set(Platform.__members__.keys())


def test_production_trees_platform_attrs_exist_on_enum():
    """Every ``Platform.<ATTR>`` AST expression across production trees is a declared ``Platform`` member."""
    violations = scan_platform_enum_attrs(REPO)
    assert violations == [], "missing Platform enum members:\n" + "\n".join(violations)


def test_run_agent_progress_threading_uses_reply_anchor_trait_not_feishu_enum():
    """Progress status metadata follows ``thread_reply_anchor`` instead of ``Platform.FEISHU``."""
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
