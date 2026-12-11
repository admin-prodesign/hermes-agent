"""An image-only thread reply must not start mention repair."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from gateway.config import PlatformConfig
from plugins.platforms.mattermost.adapter import MattermostAdapter


def _adapter() -> MattermostAdapter:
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
    adapter._bot_user_id = "bot-id"
    return adapter


def _post(message: str, post_id: str = "trigger") -> dict:
    return {
        "id": post_id,
        "user_id": "user-1",
        "root_id": "root-1",
        "channel_id": "chan-1",
        "message": message,
        "file_ids": ["file-1"],
    }


@pytest.mark.asyncio
async def test_image_only_reply_does_not_start_mention_repair():
    adapter = _adapter()
    adapter._api_get = AsyncMock(side_effect=AssertionError("must not fetch the thread"))

    started = await adapter._try_mention_repair_from_empty_reply(
        _post(""), {"channel_type": "O"},
    )

    assert started is False
    adapter._api_get.assert_not_called()


@pytest.mark.asyncio
async def test_mention_with_other_text_does_not_start_mention_repair():
    adapter = _adapter()
    adapter._api_get = AsyncMock(side_effect=AssertionError("must not fetch the thread"))

    started = await adapter._try_mention_repair_from_empty_reply(
        _post("@pdone look at this"), {"channel_type": "O"},
    )

    assert started is False
    adapter._api_get.assert_not_called()


@pytest.mark.asyncio
async def test_mention_only_reply_still_replays_the_prior_post():
    adapter = _adapter()
    adapter._api_get = AsyncMock(return_value={
        "posts": {
            "prior": {
                "id": "prior",
                "user_id": "user-1",
                "message": "the link changed",
                "create_at": 1,
            },
            "trigger": {
                "id": "trigger",
                "user_id": "user-1",
                "message": "@pdone",
                "create_at": 2,
            },
        },
    })
    adapter._dispatch_inbound_post = AsyncMock()

    started = await adapter._try_mention_repair_from_empty_reply(
        _post("@pdone"), {"channel_type": "O"},
    )

    assert started is True
    adapter._dispatch_inbound_post.assert_awaited_once()
    source_post = adapter._dispatch_inbound_post.await_args.args[0]
    assert source_post["id"] == "prior"
