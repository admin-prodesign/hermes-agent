"""Mattermost auto thread-root heading behavior in direct messages."""

import json

import pytest
from unittest.mock import AsyncMock

from gateway.config import PlatformConfig


def _make_adapter():
    from plugins.platforms.mattermost.adapter import MattermostAdapter

    return MattermostAdapter(
        PlatformConfig(
            enabled=True,
            token="test-token",
            extra={"url": "https://mm.example.com"},
        ),
    )


class TestMattermostAutoThreadRootHeadingDm:
    def setup_method(self):
        self.adapter = _make_adapter()
        self.adapter._bot_user_id = "bot_user_id"
        self.adapter.config.extra["auto_thread_root_heading"] = True
        self.adapter.handle_message = AsyncMock()

    def _dm_reply_event(self, message="Follow-up reply"):
        post_data = {
            "id": "reply_post",
            "root_id": "root_post",
            "user_id": "user_123",
            "channel_id": "dm_chan_1",
            "message": message,
        }
        return {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),
                "channel_type": "D",
                "sender_name": "@alice",
            },
        }

    @pytest.mark.asyncio
    async def test_dm_thread_reply_adds_heading_like_channel_reply(self):
        self.adapter._api_get = AsyncMock(return_value={
            "id": "root_post",
            "message": "Can you review this?",
            "delete_at": 0,
        })
        self.adapter._generate_thread_root_heading_title = AsyncMock(
            return_value="DM 檢討 / DM Review",
        )
        self.adapter._api_put = AsyncMock(return_value={"id": "root_post"})

        await self.adapter._handle_ws_event(self._dm_reply_event("sure"))

        self.adapter._api_put.assert_awaited_once_with(
            "posts/root_post/patch",
            {"message": "##### DM 檢討 / DM Review\n\nCan you review this?"},
        )

    @pytest.mark.asyncio
    async def test_dm_top_level_post_does_not_patch_heading(self):
        self.adapter._api_get = AsyncMock(return_value={"message": "Root"})
        self.adapter._generate_thread_root_heading_title = AsyncMock(return_value="ignored")
        self.adapter._api_put = AsyncMock(return_value={"id": "dm_root"})
        post_data = {
            "id": "dm_root",
            "root_id": "",
            "user_id": "user_123",
            "channel_id": "dm_chan_1",
            "message": "New DM thread",
        }
        event = {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),
                "channel_type": "D",
                "sender_name": "@peer",
            },
        }

        await self.adapter._handle_ws_event(event)

        self.adapter._api_get.assert_not_awaited()
        self.adapter._generate_thread_root_heading_title.assert_not_awaited()
        self.adapter._api_put.assert_not_awaited()