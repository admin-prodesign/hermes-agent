"""Mattermost DM thread isolation under reply_mode=thread.

Top-level DM posts must promote ``thread_id`` to the post id, matching channels,
so concurrent DMs do not share one unthreaded session and async wakes stay in
the originating thread.
"""

import json
from unittest.mock import AsyncMock

import pytest

from gateway.config import PlatformConfig
from gateway.platforms.base import _thread_metadata_for_source
from gateway.session import build_session_key
from plugins.platforms.mattermost.adapter import MattermostAdapter


def _make_adapter():
    config = PlatformConfig(
        enabled=True,
        token="test-token",
        extra={"url": "https://mm.example.com"},
    )
    return MattermostAdapter(config)


def _dm_posted_event(post_id, message="hello", *, root_id="", channel_id="dm_chan"):
    post = {
        "id": post_id,
        "user_id": "user_123",
        "channel_id": channel_id,
        "message": message,
        "root_id": root_id,
    }
    return {
        "event": "posted",
        "data": {
            "post": json.dumps(post),
            "channel_type": "D",
            "sender_name": "@alice",
        },
    }


def _dm_thread_adapter(*, reply_mode="thread"):
    adapter = _make_adapter()
    adapter._reply_mode = reply_mode
    adapter._bot_user_id = "bot_user_id"
    adapter._bot_username = "hermes-bot"
    adapter.handle_message = AsyncMock()
    adapter._fetch_thread_context = AsyncMock(return_value=(None, [], []))
    return adapter


class TestMattermostDmThreadIsolation:
    """Top-level DMs in thread mode must isolate sessions the same way channels do."""

    @pytest.mark.asyncio
    async def test_top_level_dm_post_is_thread_root_when_reply_mode_thread(self):
        adapter = _dm_thread_adapter(reply_mode="thread")

        await adapter._handle_ws_event(_dm_posted_event("dm_post_1"))

        source = adapter.handle_message.call_args[0][0].source
        assert source.chat_type == "dm"
        assert source.thread_id == "dm_post_1"
        assert source.message_id == "dm_post_1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reply_mode", ["off", "flat"])
    async def test_top_level_dm_post_stays_unthreaded_when_reply_mode_is_not_thread(
        self, reply_mode
    ):
        adapter = _dm_thread_adapter(reply_mode=reply_mode)

        await adapter._handle_ws_event(_dm_posted_event("dm_post_1"))

        source = adapter.handle_message.call_args[0][0].source
        assert source.thread_id is None

    @pytest.mark.asyncio
    async def test_concurrent_top_level_dm_posts_get_distinct_session_keys(self):
        adapter = _dm_thread_adapter(reply_mode="thread")
        await adapter._handle_ws_event(_dm_posted_event("dm_post_1", "first question"))
        await adapter._handle_ws_event(_dm_posted_event("dm_post_2", "second question"))

        events = [call.args[0] for call in adapter.handle_message.call_args_list]
        keys = [build_session_key(event.source) for event in events]
        assert keys == [
            "agent:main:mattermost:dm:dm_chan:dm_post_1",
            "agent:main:mattermost:dm:dm_chan:dm_post_2",
        ]
        assert events[0].source.thread_id == "dm_post_1"
        assert events[1].source.thread_id == "dm_post_2"

    @pytest.mark.asyncio
    async def test_dm_thread_reply_reuses_root_session_key(self):
        adapter = _dm_thread_adapter(reply_mode="thread")
        await adapter._handle_ws_event(_dm_posted_event("dm_post_1", "start work"))
        await adapter._handle_ws_event(
            _dm_posted_event("dm_reply_1", "follow up", root_id="dm_post_1"),
        )

        events = [call.args[0] for call in adapter.handle_message.call_args_list]
        root_key = build_session_key(events[0].source)
        reply_key = build_session_key(events[1].source)
        assert events[0].source.thread_id == "dm_post_1"
        assert events[1].source.thread_id == "dm_post_1"
        assert root_key == reply_key == "agent:main:mattermost:dm:dm_chan:dm_post_1"

    @pytest.mark.asyncio
    async def test_async_completion_wake_posts_into_origin_dm_thread(self):
        """Synthetic completion clears reply_to; origin.thread_id must still thread the post."""
        adapter = _dm_thread_adapter(reply_mode="thread")
        await adapter._handle_ws_event(_dm_posted_event("dm_post_1", "start work"))
        source = adapter.handle_message.call_args[0][0].source
        metadata = _thread_metadata_for_source(source)
        assert metadata is not None
        assert metadata["thread_id"] == "dm_post_1"

        adapter._api_get = AsyncMock(return_value={"id": "dm_post_1", "root_id": ""})
        adapter._api_post = AsyncMock(return_value={"id": "wake_post"})
        result = await adapter.send(
            "dm_chan",
            "background job finished",
            reply_to=None,
            metadata=metadata,
        )

        assert result.success is True
        payload = adapter._api_post.call_args[0][1]
        assert payload["channel_id"] == "dm_chan"
        assert payload["root_id"] == "dm_post_1"
