"""Mattermost mention-repair on empty @mention-only thread replies."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from gateway.config import PlatformConfig


def _make_mention_repair_adapter():
    from plugins.platforms.mattermost.adapter import MattermostAdapter

    adapter = MattermostAdapter(
        PlatformConfig(
            enabled=True,
            token="test-token",
            extra={
                "url": "https://mm.example.com",
                "mention_repair_on_empty_reply": True,
            },
        ),
    )
    adapter._bot_username = "pdone"
    return adapter


def _thread_reply_post(*, message: str) -> tuple[dict, dict]:
    post = {
        "id": "mention-reply",
        "root_id": "root-1",
        "user_id": "user-1",
        "channel_id": "ch-1",
        "message": message,
    }
    data = {"channel_type": "O", "sender_name": "@human"}
    return post, data


@pytest.mark.asyncio
async def test_empty_message_does_not_fetch_thread_or_repair():
    adapter = _make_mention_repair_adapter()
    adapter._api_get = AsyncMock()
    post, data = _thread_reply_post(message="")

    result = await adapter._try_mention_repair_from_empty_reply(post, data)

    assert result is False
    adapter._api_get.assert_not_awaited()


@pytest.mark.asyncio
async def test_mention_plus_other_text_does_not_fetch_thread_or_repair():
    adapter = _make_mention_repair_adapter()
    adapter._api_get = AsyncMock()
    post, data = _thread_reply_post(message="@pdone look at this")

    result = await adapter._try_mention_repair_from_empty_reply(post, data)

    assert result is False
    adapter._api_get.assert_not_awaited()


@pytest.mark.asyncio
async def test_mention_only_reply_replays_prior_unmentioned_post():
    adapter = _make_mention_repair_adapter()
    prior_post = {
        "id": "prior-post",
        "user_id": "user-1",
        "channel_id": "ch-1",
        "message": "image context from earlier",
        "create_at": 200,
    }
    adapter._api_get = AsyncMock(
        return_value={
            "posts": {
                "mention-reply": {
                    "id": "mention-reply",
                    "user_id": "user-1",
                    "message": "@pdone",
                    "create_at": 300,
                },
                "prior-post": prior_post,
            },
        },
    )
    adapter._dispatch_inbound_post = AsyncMock()
    post, data = _thread_reply_post(message="@pdone")

    result = await adapter._try_mention_repair_from_empty_reply(post, data)

    assert result is True
    adapter._api_get.assert_awaited_once_with("posts/root-1/thread")
    adapter._dispatch_inbound_post.assert_awaited_once()
    dispatched_args, dispatched_kwargs = adapter._dispatch_inbound_post.await_args
    dispatched_post, dispatched_data, message_text = dispatched_args
    assert dispatched_kwargs == {"thread_id_override": "root-1"}
    assert dispatched_post is prior_post
    assert message_text == "image context from earlier"
    assert dispatched_data is data


@pytest.mark.asyncio
async def test_mention_only_reply_replays_latest_same_author_unmentioned_post():
    """A bare @mention replays that sender's newest unmentioned thread post, not the root."""
    adapter = _make_mention_repair_adapter()
    root = {
        "id": "root-1",
        "user_id": "user-1",
        "channel_id": "ch-1",
        "message": "old root context",
        "create_at": 100,
    }
    latest = {
        "id": "latest-unmentioned",
        "user_id": "user-1",
        "channel_id": "ch-1",
        "message": "the real request",
        "create_at": 450,
    }
    thread = {
        "posts": {
            "root-1": root,
            "other-author": {
                "id": "other-author",
                "user_id": "user-2",
                "message": "someone else",
                "create_at": 400,
            },
            "already-mentioned": {
                "id": "already-mentioned",
                "user_id": "user-1",
                "message": "@pdone already asked",
                "create_at": 300,
            },
            "deleted-newer": {
                "id": "deleted-newer",
                "user_id": "user-1",
                "message": "deleted newer",
                "create_at": 500,
                "delete_at": 1,
            },
            "latest-unmentioned": latest,
            "mention-reply": {
                "id": "mention-reply",
                "user_id": "user-1",
                "message": "@pdone",
                "create_at": 600,
            },
        },
    }

    async def _api_get(path):
        if path == "posts/root-1":
            return root
        if path == "posts/root-1/thread":
            return thread
        raise AssertionError(path)

    adapter._api_get = AsyncMock(side_effect=_api_get)
    adapter._dispatch_inbound_post = AsyncMock()
    post, data = _thread_reply_post(message="@pdone")

    result = await adapter._try_mention_repair_from_empty_reply(post, data)

    assert result is True
    adapter._api_get.assert_awaited_once_with("posts/root-1/thread")
    dispatched_post, _data, message_text = (
        adapter._dispatch_inbound_post.await_args.args
    )
    assert dispatched_post["id"] == "latest-unmentioned"
    assert message_text == "the real request"
