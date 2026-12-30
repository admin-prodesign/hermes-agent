"""Tests for Mattermost platform adapter."""
import json
import os
import time
from types import SimpleNamespace
import pytest
from unittest.mock import MagicMock, patch, AsyncMock

from gateway.config import Platform, PlatformConfig
from gateway.platforms.event import MessageType
from gateway.run import (
    _resolve_gateway_display_bool,
    _resolve_progress_thread_id,
)


class TestMattermostProgressThreadRouting:
    def test_top_level_mattermost_progress_uses_event_message_id(self):
        assert _resolve_progress_thread_id(
            Platform.MATTERMOST,
            source_thread_id=None,
            event_message_id="top_post_123",
        ) == "top_post_123"


class TestMattermostDisplayHygiene:

    def test_mattermost_platform_opt_in_can_enable_interim_assistant_messages(self):
        """Mattermost can still opt into commentary explicitly per platform."""
        user_config = {
            "display": {
                "interim_assistant_messages": False,
                "platforms": {
                    "mattermost": {"interim_assistant_messages": True},
                },
            }
        }

        assert _resolve_gateway_display_bool(
            user_config,
            "mattermost",
            "interim_assistant_messages",
            default=True,
            platform=Platform.MATTERMOST,
            require_platform_override_for={Platform.MATTERMOST},
        ) is True


    def test_global_thinking_progress_still_applies_to_other_platforms(self):
        """The Mattermost guard must not silently neuter Telegram/other chats."""
        user_config = {"display": {"thinking_progress": True}}

        assert _resolve_gateway_display_bool(
            user_config,
            "telegram",
            "thinking_progress",
            default=False,
            platform=Platform.TELEGRAM,
            require_platform_override_for={Platform.MATTERMOST},
        ) is True


# ---------------------------------------------------------------------------
# Platform & Config
# ---------------------------------------------------------------------------

class TestMattermostConfigLoading:


    def test_mattermost_home_channel(self, monkeypatch):
        monkeypatch.setenv("MATTERMOST_TOKEN", "mm-tok-abc123")
        monkeypatch.setenv("MATTERMOST_URL", "https://mm.example.com")
        monkeypatch.setenv("MATTERMOST_HOME_CHANNEL", "ch_abc123")
        monkeypatch.setenv("MATTERMOST_HOME_CHANNEL_NAME", "General")

        from gateway.config import GatewayConfig, _apply_env_overrides
        config = GatewayConfig()
        _apply_env_overrides(config)

        home = config.get_home_channel(Platform.MATTERMOST)
        assert home is not None
        assert home.chat_id == "ch_abc123"
        assert home.name == "General"


# ---------------------------------------------------------------------------
# Adapter format / truncate
# ---------------------------------------------------------------------------

def _make_adapter():
    """Create a MattermostAdapter with mocked config."""
    from plugins.platforms.mattermost.adapter import MattermostAdapter
    config = PlatformConfig(
        enabled=True,
        token="test-token",
        extra={"url": "https://mm.example.com"},
    )
    adapter = MattermostAdapter(config)
    return adapter


class TestMattermostFormatMessage:
    def setup_method(self):
        self.adapter = _make_adapter()

    def test_image_markdown_to_url(self):
        """![alt](url) should be converted to just the URL."""
        result = self.adapter.format_message("![cat](https://img.example.com/cat.png)")
        assert result == "https://img.example.com/cat.png"


    def test_regular_markdown_preserved(self):
        """Regular markdown (bold, italic, code) should be kept as-is."""
        content = "**bold** and *italic* and `code`"
        assert self.adapter.format_message(content) == content


class TestMattermostTruncateMessage:
    def setup_method(self):
        self.adapter = _make_adapter()


# ---------------------------------------------------------------------------
# Send
# ---------------------------------------------------------------------------

class TestMattermostSend:
    def setup_method(self):
        self.adapter = _make_adapter()
        self.adapter._session = MagicMock()

    @pytest.mark.asyncio
    async def test_send_calls_api_post(self):
        """send() should POST to /api/v4/posts with channel_id and message."""
        mock_resp = AsyncMock()
        mock_resp.status = 200
        mock_resp.json = AsyncMock(return_value={"id": "post123"})
        mock_resp.text = AsyncMock(return_value="")
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)

        self.adapter._session.post = MagicMock(return_value=mock_resp)

        result = await self.adapter.send("channel_1", "Hello!")

        assert result.success is True
        assert result.message_id == "post123"

        # Verify post was called with correct URL
        call_args = self.adapter._session.post.call_args
        assert "/api/v4/posts" in call_args[0][0]
        # Verify payload
        payload = call_args[1]["json"]
        assert payload["channel_id"] == "channel_1"
        assert payload["message"] == "Hello!"


    @pytest.mark.asyncio
    async def test_send_with_thread_reply(self):
        """When reply_mode is 'thread', reply_to should become root_id."""
        self.adapter._reply_mode = "thread"

        mock_resp = AsyncMock()
        mock_resp.status = 200
        mock_resp.json = AsyncMock(return_value={"id": "post456"})
        mock_resp.text = AsyncMock(return_value="")
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)

        # send() now calls _resolve_root_id → _api_get("posts/<id>") first
        # to make sure root_id points to a thread root, so we need to mock
        # the GET too.  Return an empty dict (no root_id) so the resolver
        # falls back to the original reply_to as the root.
        mock_get_resp = AsyncMock()
        mock_get_resp.status = 200
        mock_get_resp.json = AsyncMock(return_value={"id": "root_post", "root_id": ""})
        mock_get_resp.text = AsyncMock(return_value="")
        mock_get_resp.__aenter__ = AsyncMock(return_value=mock_get_resp)
        mock_get_resp.__aexit__ = AsyncMock(return_value=False)

        self.adapter._session.post = MagicMock(return_value=mock_resp)
        self.adapter._session.get = MagicMock(return_value=mock_get_resp)

        result = await self.adapter.send("channel_1", "Reply!", reply_to="root_post")

        assert result.success is True
        payload = self.adapter._session.post.call_args[1]["json"]
        assert payload["root_id"] == "root_post"


    @pytest.mark.asyncio
    async def test_progress_send_with_invalid_thread_root_never_falls_back_flat(self):
        """Tool/status/progress bubbles must stay quiet when the thread is broken."""
        self.adapter._reply_mode = "thread"
        self.adapter._api_get = AsyncMock(return_value={"id": "bad_root", "root_id": ""})
        self.adapter._last_post_status = 400
        self.adapter._last_post_error = "api.context.invalid_param.app_error: invalid root_id"
        self.adapter._api_post = AsyncMock(return_value={})

        result = await self.adapter.send(
            "channel_1",
            "⚙️ terminal...",
            metadata={"thread_id": "bad_root"},
        )

        assert result.success is False
        assert self.adapter._api_post.call_count == 1
        payload = self.adapter._api_post.call_args_list[0][0][1]
        assert payload["root_id"] == "bad_root"

    @pytest.mark.asyncio
    async def test_notify_send_with_invalid_thread_root_falls_back_flat_with_warning(self):
        """Notify-worthy replies may fall back flat so the answer is not lost."""
        self.adapter._reply_mode = "thread"
        self.adapter._api_get = AsyncMock(return_value={"id": "bad_root", "root_id": ""})
        self.adapter._last_post_status = 400
        self.adapter._last_post_error = "api.context.invalid_param.app_error: invalid root_id"
        self.adapter._api_post = AsyncMock(side_effect=[{}, {"id": "flat_final"}])

        result = await self.adapter.send(
            "channel_1",
            "Final answer body",
            reply_to="bad_root",
            metadata={"notify": True},
        )

        assert result.success is True
        assert result.message_id == "flat_final"
        assert self.adapter._api_post.call_count == 2
        threaded_payload = self.adapter._api_post.call_args_list[0][0][1]
        flat_payload = self.adapter._api_post.call_args_list[1][0][1]
        assert threaded_payload["root_id"] == "bad_root"
        assert "root_id" not in flat_payload
        assert flat_payload["channel_id"] == "channel_1"
        assert "Mattermost thread delivery failed" in flat_payload["message"]
        assert "Final answer body" in flat_payload["message"]


    @pytest.mark.asyncio
    async def test_progress_send_with_broken_thread_and_no_recorded_error_stays_quiet(self):
        """Same rule when no post error was recorded: still no flat fallback."""
        self.adapter._reply_mode = "thread"
        self.adapter._api_get = AsyncMock(return_value={"id": "bad_root", "root_id": ""})
        self.adapter._api_post = AsyncMock(return_value={})

        result = await self.adapter.send(
            "channel_1",
            "⚙️ terminal...",
            metadata={"thread_id": "bad_root"},
        )

        assert result.success is False
        assert self.adapter._api_post.call_count == 1
        payload = self.adapter._api_post.call_args_list[0][0][1]
        assert payload["root_id"] == "bad_root"


# ---------------------------------------------------------------------------
# WebSocket event parsing
# ---------------------------------------------------------------------------

class TestMattermostWebSocketParsing:
    def setup_method(self):
        self.adapter = _make_adapter()
        self.adapter._bot_user_id = "bot_user_id"
        self.adapter._bot_username = "hermes-bot"
        # Mock handle_message to capture the MessageEvent without processing
        self.adapter.handle_message = AsyncMock()

    @pytest.mark.asyncio
    async def test_parse_posted_event(self):
        """'posted' events should extract message from double-encoded post JSON."""
        post_data = {
            "id": "post_abc",
            "user_id": "user_123",
            "channel_id": "chan_456",
            "message": "@bot_user_id Hello from Matrix!",
        }
        event = {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),  # double-encoded JSON string
                "channel_type": "O",
                "sender_name": "@alice",
            },
        }

        await self.adapter._handle_ws_event(event)
        assert self.adapter.handle_message.called
        msg_event = self.adapter.handle_message.call_args[0][0]
        # @mention is stripped from the message text
        assert msg_event.text == "Hello from Matrix!"
        assert msg_event.message_id == "post_abc"

    @pytest.mark.asyncio
    async def test_known_peer_bot_is_marked_on_the_inbound_source(self):
        """Regression for #137027: configured peer bots must enter the loop guard."""
        self.adapter.config.extra["bot_users"] = ["peer_bot"]
        self.adapter._download_attachments = AsyncMock(return_value=([], []))
        post_data = {
            "id": "post_from_peer", "user_id": "peer_bot", "channel_id": "dm_456", "message": "ping",
        }
        event = {
            "event": "posted",
            "data": {"post": json.dumps(post_data), "channel_type": "D", "sender_name": "@peer"},
        }

        await self.adapter._handle_ws_event(event)

        assert self.adapter.handle_message.await_args.args[0].source.is_bot is True


    @pytest.mark.asyncio
    async def test_ignore_system_posts(self):
        """Posts with a 'type' field (system messages) should be ignored."""
        post_data = {
            "id": "sys_post",
            "user_id": "user_123",
            "channel_id": "chan_456",
            "message": "user joined",
            "type": "system_join_channel",
        }
        event = {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),
                "channel_type": "O",
            },
        }

        await self.adapter._handle_ws_event(event)
        assert not self.adapter.handle_message.called


    @pytest.mark.asyncio
    async def test_leading_space_slash_command_is_command(self):
        """Mattermost mobile suggests leading-space slash commands."""
        post_data = {
            "id": "post_cmd",
            "user_id": "user_123",
            "channel_id": "chan_dm",
            "message": " /new",
        }
        event = {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),
                "channel_type": "D",
                "sender_name": "@bob",
            },
        }

        await self.adapter._handle_ws_event(event)
        assert self.adapter.handle_message.called
        msg_event = self.adapter.handle_message.call_args[0][0]
        assert msg_event.text == "/new"
        assert msg_event.message_type is MessageType.COMMAND
        assert msg_event.get_command() == "new"


# ---------------------------------------------------------------------------
# Renamed bot: current username plus configured legacy usernames
# ---------------------------------------------------------------------------

def _channel_post_event(message: str) -> dict:
    post = {"id": "post_rename", "user_id": "user_123", "channel_id": "chan_456", "message": message}
    return {"event": "posted", "data": {"post": json.dumps(post), "channel_type": "O", "sender_name": "@alice"}}


def _renamed_bot_adapter(legacy=None):
    from plugins.platforms.mattermost.adapter import MattermostAdapter
    extra = {"url": "https://mm.example.com"}
    if legacy is not None:
        extra["legacy_bot_usernames"] = legacy
    adapter = MattermostAdapter(PlatformConfig(enabled=True, token="test-token", extra=extra))
    adapter._bot_user_id = "renamed_bot_id"
    adapter._bot_username = "pdone"
    adapter.handle_message = AsyncMock()
    return adapter


class TestMattermostRenamedBotMentions:
    @pytest.mark.asyncio
    async def test_current_username_mention_is_accepted_and_stripped(self):
        adapter = _renamed_bot_adapter()
        await adapter._handle_ws_event(_channel_post_event("@pdone status please"))
        assert adapter.handle_message.call_args[0][0].text == "status please"

    @pytest.mark.asyncio
    async def test_legacy_username_is_not_a_mention_by_default(self):
        adapter = _renamed_bot_adapter()
        await adapter._handle_ws_event(_channel_post_event("@pd_one_bot status please"))
        assert not adapter.handle_message.called

    @pytest.mark.asyncio
    @pytest.mark.parametrize("legacy", [["pd_one_bot"], "@pd_one_bot, ", ("pd_one_bot",)])
    async def test_configured_legacy_username_is_accepted_and_stripped(self, legacy):
        adapter = _renamed_bot_adapter(legacy)
        await adapter._handle_ws_event(_channel_post_event("@pd_one_bot status please"))
        assert adapter.handle_message.call_args[0][0].text == "status please"

    @pytest.mark.asyncio
    async def test_current_username_still_works_with_legacy_configured(self):
        adapter = _renamed_bot_adapter(["pd_one_bot"])
        await adapter._handle_ws_event(_channel_post_event("@pdone status please"))
        assert adapter.handle_message.call_args[0][0].text == "status please"

    def test_yaml_bridge_seeds_legacy_usernames_into_extra(self):
        from plugins.platforms.mattermost.adapter import _apply_yaml_config
        seeded = _apply_yaml_config({}, {"legacy_bot_usernames": ["pd_one_bot"]}) or {}
        assert seeded.get("legacy_bot_usernames") == ["pd_one_bot"]


# ---------------------------------------------------------------------------
# Mention behavior (require_mention + free_response_channels)
# ---------------------------------------------------------------------------

class TestMattermostMentionBehavior:
    def setup_method(self):
        self.adapter = _make_adapter()
        self.adapter._bot_user_id = "bot_user_id"
        self.adapter._bot_username = "hermes-bot"
        self.adapter.handle_message = AsyncMock()

    def _make_event(self, message, channel_type="O", channel_id="chan_456"):
        post_data = {
            "id": "post_mention",
            "user_id": "user_123",
            "channel_id": channel_id,
            "message": message,
        }
        return {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),
                "channel_type": channel_type,
                "sender_name": "@alice",
            },
        }

    @pytest.mark.asyncio
    async def test_require_mention_true_skips_without_mention(self):
        """Default: messages without @mention in channels are skipped."""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MATTERMOST_REQUIRE_MENTION", None)
            os.environ.pop("MATTERMOST_FREE_RESPONSE_CHANNELS", None)
            await self.adapter._handle_ws_event(self._make_event("hello"))
            assert not self.adapter.handle_message.called


    @pytest.mark.asyncio
    async def test_free_response_channel_responds_without_mention(self):
        """Messages in free-response channels don't need @mention."""
        with patch.dict(os.environ, {"MATTERMOST_FREE_RESPONSE_CHANNELS": "chan_456,chan_789"}):
            os.environ.pop("MATTERMOST_REQUIRE_MENTION", None)
            await self.adapter._handle_ws_event(self._make_event("hello", channel_id="chan_456"))
            assert self.adapter.handle_message.called


# ---------------------------------------------------------------------------
# File upload (send_image)
# ---------------------------------------------------------------------------

class TestMattermostFileUpload:
    def setup_method(self):
        self.adapter = _make_adapter()
        self.adapter._session = MagicMock()

    @pytest.mark.asyncio
    @patch("utils.url_safety.is_safe_url", return_value=True)
    async def test_send_image_downloads_and_uploads(self, _mock_safe):
        """send_image should download the URL, upload via /api/v4/files, then post."""
        # Mock the download (GET)
        mock_dl_resp = AsyncMock()
        mock_dl_resp.status = 200
        mock_dl_resp.headers = {}

        async def _body(_size):
            yield b"\x89PNG\x00fake-image-data"

        mock_dl_resp.content = MagicMock(iter_chunked=_body)
        mock_dl_resp.content_type = "image/png"
        mock_dl_resp.__aenter__ = AsyncMock(return_value=mock_dl_resp)
        mock_dl_resp.__aexit__ = AsyncMock(return_value=False)

        # Mock the upload (POST to /files)
        mock_upload_resp = AsyncMock()
        mock_upload_resp.status = 200
        mock_upload_resp.json = AsyncMock(return_value={
            "file_infos": [{"id": "file_abc123"}]
        })
        mock_upload_resp.text = AsyncMock(return_value="")
        mock_upload_resp.__aenter__ = AsyncMock(return_value=mock_upload_resp)
        mock_upload_resp.__aexit__ = AsyncMock(return_value=False)

        # Mock the post (POST to /posts)
        mock_post_resp = AsyncMock()
        mock_post_resp.status = 200
        mock_post_resp.json = AsyncMock(return_value={"id": "post_with_file"})
        mock_post_resp.text = AsyncMock(return_value="")
        mock_post_resp.__aenter__ = AsyncMock(return_value=mock_post_resp)
        mock_post_resp.__aexit__ = AsyncMock(return_value=False)

        # Route calls: first GET (download), then POST (upload), then POST (create post)
        self.adapter._session.get = MagicMock(return_value=mock_dl_resp)
        post_call_count = 0
        original_post_returns = [mock_upload_resp, mock_post_resp]

        def post_side_effect(*args, **kwargs):
            nonlocal post_call_count
            resp = original_post_returns[min(post_call_count, len(original_post_returns) - 1)]
            post_call_count += 1
            return resp

        self.adapter._session.post = MagicMock(side_effect=post_side_effect)

        result = await self.adapter.send_image(
            "channel_1", "https://img.example.com/cat.png", caption="A cat"
        )

        assert result.success is True
        assert result.message_id == "post_with_file"

    def test_unicode_filename_is_not_percent_encoded(self):
        from plugins.platforms.mattermost.adapter import _build_file_upload_form

        name = "01-良器-工作規則 Pro-Design Work Rules.docx"
        form = _build_file_upload_form("chan", b"docx", name)
        header = form()._parts[1][0].headers["Content-Disposition"]
        assert name in header
        assert "%E8%89%AF" not in header
        assert "%20" not in header

    def test_ascii_filename_is_unchanged(self):
        from plugins.platforms.mattermost.adapter import _build_file_upload_form

        form = _build_file_upload_form("chan", b"pdf", "preview.pdf", "application/pdf")
        header = form()._parts[1][0].headers["Content-Disposition"]
        assert 'filename="preview.pdf"' in header

    def test_header_controls_are_replaced_before_unquoted_filename(self):
        from plugins.platforms.mattermost.adapter import _build_file_upload_form

        form = _build_file_upload_form("chan", b"x", "bad\r\nname\x00.docx")
        header = form()._parts[1][0].headers["Content-Disposition"]
        assert "\r" not in header
        assert "\n" not in header
        assert "\x00" not in header
        assert "bad__name_.docx" in header

    @pytest.mark.asyncio
    async def test_upload_file_posts_shared_form(self):
        from plugins.platforms.mattermost.adapter import _build_file_upload_form

        mock_upload_resp = AsyncMock()
        mock_upload_resp.status = 200
        mock_upload_resp.json = AsyncMock(return_value={"file_infos": [{"id": "file_zh"}]})
        mock_upload_resp.text = AsyncMock(return_value="")
        mock_upload_resp.__aenter__ = AsyncMock(return_value=mock_upload_resp)
        mock_upload_resp.__aexit__ = AsyncMock(return_value=False)
        self.adapter._session.post = MagicMock(return_value=mock_upload_resp)
        self.adapter._base_url = "https://mm.example.com"

        file_id = await self.adapter._upload_file("chan", b"docx", "良器.docx")

        assert file_id == "file_zh"
        posted = self.adapter._session.post.call_args.kwargs["data"]
        assert posted is not None
        header = posted()._parts[1][0].headers["Content-Disposition"]
        assert "良器.docx" in header
        assert "%E8%89%AF" not in header
        assert posted()._parts[0][0].headers["Content-Disposition"]
        built = _build_file_upload_form("chan", b"docx", "良器.docx")
        assert "良器.docx" in built()._parts[1][0].headers["Content-Disposition"]

    @pytest.mark.asyncio
    async def test_standalone_send_uses_shared_form_builder(self, tmp_path, monkeypatch):
        from plugins.platforms.mattermost import adapter as mm

        path = tmp_path / "良器.docx"
        path.write_bytes(b"docx")
        seen = {}

        def fake_builder(channel_id, file_data, filename, content_type=None):
            seen["call"] = (channel_id, file_data, filename, content_type)
            return _sentinel

        _sentinel = object()
        monkeypatch.setattr(mm, "_build_file_upload_form", fake_builder)

        class _Resp:
            def __init__(self, payload):
                self.status = 201
                self._payload = payload

            async def text(self):
                return ""

            async def json(self):
                return self._payload

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class _Session:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def post(self, url, **kwargs):
                seen.setdefault("posts", []).append((url, kwargs.get("data")))
                if url.endswith("/files"):
                    return _Resp({"file_infos": [{"id": "fid"}]})
                return _Resp({"id": "postid"})

        monkeypatch.setattr("aiohttp.ClientSession", _Session)
        result = await mm._standalone_send(
            PlatformConfig(enabled=True, token="tok", extra={"url": "https://mm.example.com"}),
            "chan",
            "msg",
            media_files=[str(path)],
        )

        assert result["success"] is True
        assert seen["call"][0] == "chan"
        assert seen["call"][1] == b"docx"
        assert seen["call"][2] == "良器.docx"
        assert seen["posts"][0][1] is _sentinel


# ---------------------------------------------------------------------------
# Dedup cache
# ---------------------------------------------------------------------------

class TestMattermostDedup:
    def setup_method(self):
        self.adapter = _make_adapter()
        self.adapter._bot_user_id = "bot_user_id"
        # Mock handle_message to capture calls without processing
        self.adapter.handle_message = AsyncMock()


# ---------------------------------------------------------------------------
# Requirements check
# ---------------------------------------------------------------------------

class TestMattermostRequirements:
    def test_check_requirements_with_token_and_url(self, monkeypatch):
        monkeypatch.setenv("MATTERMOST_TOKEN", "test-token")
        monkeypatch.setenv("MATTERMOST_URL", "https://mm.example.com")
        from plugins.platforms.mattermost.adapter import check_mattermost_requirements
        assert check_mattermost_requirements() is True


    def test_validate_config_accepts_platform_values(self, monkeypatch):
        monkeypatch.delenv("MATTERMOST_TOKEN", raising=False)
        monkeypatch.delenv("MATTERMOST_URL", raising=False)
        from plugins.platforms.mattermost.adapter import validate_mattermost_config

        config = PlatformConfig(
            enabled=True,
            token="cfg-token",
            extra={"url": "https://mm.example.com"},
        )
        assert validate_mattermost_config(config) is True


# ---------------------------------------------------------------------------
# Media type propagation (MIME types, not bare strings)
# ---------------------------------------------------------------------------

class TestMattermostMediaTypes:
    """Verify that media_types contains actual MIME types (e.g. 'image/png')
    rather than bare category strings ('image'), so downstream
    ``mtype.startswith("image/")`` checks in run.py work correctly."""

    def setup_method(self):
        self.adapter = _make_adapter()
        self.adapter._bot_user_id = "bot_user_id"
        self.adapter.handle_message = AsyncMock()
        self.adapter.set_authorization_check(lambda *args, **kwargs: True)

    def _make_event(self, file_ids):
        post_data = {
            "id": "post_media",
            "user_id": "user_123",
            "channel_id": "chan_456",
            "message": "@bot_user_id file attached",
            "file_ids": file_ids,
        }
        return {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),
                "channel_type": "O",
                "sender_name": "@alice",
            },
        }

    @pytest.mark.asyncio
    async def test_image_media_type_is_full_mime(self):
        """An image attachment should produce 'image/png', not 'image'."""
        file_info = {"name": "photo.png", "mime_type": "image/png"}
        self.adapter._api_get = AsyncMock(return_value=file_info)

        async def chunks(_size):
            yield b"\x89PNG fake"

        mock_resp = AsyncMock()
        mock_resp.status = 200
        mock_resp.headers = {}
        mock_resp.content = MagicMock()
        mock_resp.content.iter_chunked = chunks
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)
        self.adapter._session = MagicMock()
        self.adapter._session.get = MagicMock(return_value=mock_resp)

        with patch("gateway.platforms.base.cache_image_from_bytes", return_value="/tmp/photo.png"):
            await self.adapter._handle_ws_event(self._make_event(["file1"]))

        msg = self.adapter.handle_message.call_args[0][0]
        assert msg.media_types == ["image/png"]
        assert msg.media_types[0].startswith("image/")

    @pytest.mark.asyncio
    async def test_unwired_authorization_check_downloads_nothing(self):
        self.adapter.set_authorization_check(None)
        self.adapter._download_attachments = AsyncMock(return_value=(["/tmp/photo.png"], ["image/png"]))

        await self.adapter._handle_ws_event(self._make_event(["file1"]))

        self.adapter._download_attachments.assert_not_awaited()
        assert self.adapter.handle_message.call_args[0][0].media_urls == []


@pytest.mark.asyncio
async def test_mattermost_top_level_channel_post_is_thread_root():
    adapter = _make_adapter()
    adapter._reply_mode = "thread"
    adapter._bot_user_id = "bot_user_id"
    adapter._bot_username = "hermes-bot"
    adapter.handle_message = AsyncMock()
    post_data = {
        "id": "top_post_123",
        "user_id": "user_123",
        "channel_id": "chan_456",
        "message": "@hermes-bot start work",
        "root_id": "",
    }
    event = {
        "event": "posted",
        "data": {
            "post": json.dumps(post_data),
            "channel_type": "O",
            "sender_name": "@alice",
        },
    }

    await adapter._handle_ws_event(event)

    msg_event = adapter.handle_message.call_args[0][0]
    assert msg_event.source.thread_id == "top_post_123"
    assert msg_event.source.message_id == "top_post_123"
    assert msg_event.message_id == "top_post_123"


# ---------------------------------------------------------------------------
# Multiplex secondary-profile scope
# ---------------------------------------------------------------------------
#
# __init__'s url/reply_mode, validate_mattermost_config's url,
# _standalone_send's url, and _handle_ws_event's require_mention/
# free_response_channels/allowed_channels, all previously read raw
# os.getenv unconditionally (only MATTERMOST_TOKEN was already scoped).
# _apply_yaml_config also wrote MATTERMOST_REQUIRE_MENTION/
# MATTERMOST_FREE_RESPONSE_CHANNELS/MATTERMOST_ALLOWED_CHANNELS into the
# process-global os.environ unconditionally. Under multiplex, os.environ
# holds the DEFAULT profile's YAML-to-env bridge output -- a secondary
# profile with its own (different or absent) Mattermost config would
# silently connect to the default profile's server, or have its
# mention-gating/channel-allowlist decisions driven by the default
# profile's settings. Mirrors the LINE/DingTalk/IRC fix for #98738.

@pytest.fixture
def multiplex_scope():
    """Install multiplex + a secondary-profile secret scope; restore after."""
    tokens = []

    def install(scope=None):
        from agent.secret_scope import set_multiplex_active, set_secret_scope

        set_multiplex_active(True)
        tokens.append(set_secret_scope(scope or {}))
        return tokens[-1]

    yield install

    from agent.secret_scope import reset_secret_scope, set_multiplex_active

    for token in reversed(tokens):
        reset_secret_scope(token)
    set_multiplex_active(False)


class TestMultiplexProfileScope:

    @pytest.mark.asyncio
    async def test_ws_event_gating_uses_scoped_settings_not_default(
        self, monkeypatch
    ):
        """A secondary profile's own require_mention/free_response_channels/
        allowed_channels (installed via the scope) must gate its messages --
        not the default profile's bridged settings."""
        from agent.secret_scope import (
            reset_secret_scope,
            set_multiplex_active,
            set_secret_scope,
        )
        from plugins.platforms.mattermost.adapter import MattermostAdapter

        monkeypatch.setenv("MATTERMOST_REQUIRE_MENTION", "true")
        monkeypatch.delenv("MATTERMOST_FREE_RESPONSE_CHANNELS", raising=False)

        adapter = _make_adapter()
        adapter._bot_user_id = "bot_user_id"
        adapter._bot_username = "hermes-bot"
        adapter.handle_message = AsyncMock()

        post_data = {
            "id": "post_scoped",
            "user_id": "user_123",
            "channel_id": "chan_456",
            "message": "hello with no mention",
        }
        event = {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),
                "channel_type": "O",
                "sender_name": "@alice",
            },
        }

        set_multiplex_active(True)
        token = set_secret_scope({"MATTERMOST_REQUIRE_MENTION": "false"})
        try:
            await adapter._handle_ws_event(event)
        finally:
            reset_secret_scope(token)
            set_multiplex_active(False)

        # The profile's own scope disables require_mention -- the message
        # must be dispatched even without an @mention, despite the default
        # profile's env bridge saying require_mention=true.
        assert adapter.handle_message.called

    def test_apply_yaml_config_scoped_skips_env_write_and_seeds_extra(
        self, multiplex_scope
    ):
        from plugins.platforms.mattermost.adapter import _apply_yaml_config

        multiplex_scope()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MATTERMOST_REQUIRE_MENTION", None)
            seeded = _apply_yaml_config({}, {"require_mention": False, "allowed_channels": ["c1"]})
            assert seeded == {"require_mention": False, "allowed_channels": ["c1"]}
            # Under a secondary profile's scope the env bridge must be
            # skipped -- writing here would leak into every other profile's
            # os.environ.
            assert "MATTERMOST_REQUIRE_MENTION" not in os.environ


def test_bot_turn_does_not_publish_runtime_status():
    """#137027: a provider-fallback diagnostic must not become a peer-bot message."""
    from gateway.run_turn_runner import TurnRunner

    turn_runner = object.__new__(TurnRunner)
    turn_runner._schedule = MagicMock()
    turn_runner._ctx = SimpleNamespace(
        mute_notification_reply=False,
        source=SimpleNamespace(platform=Platform.MATTERMOST, is_bot=True),
        _status_adapter=object(),
        _run_still_current=lambda: True,
        user_config={},
        _status_chat_id="dm_456",
        _status_thread_metadata=None,
        _cleanup_progress=False,
    )

    turn_runner._status_callback_sync("warn", "⚠️ Model fallback: unavailable")

    turn_runner._schedule.assert_not_called()


def test_configured_mattermost_bot_is_authorized(monkeypatch):
    """#137027: peer bots use Mattermost's registered bot-admission policy."""
    from gateway.run import GatewayRunner
    from gateway.session import SessionSource

    for name in ("MATTERMOST_ALLOW_BOTS", "MATTERMOST_ALLOWED_USERS", "GATEWAY_ALLOW_ALL_USERS", "GATEWAY_ALLOWED_USERS"):
        monkeypatch.delenv(name, raising=False)
    runner = object.__new__(GatewayRunner)
    runner.pairing_store = SimpleNamespace(is_approved=lambda *_a, **_kw: False)
    source = SessionSource(
        platform=Platform.MATTERMOST, chat_id="dm_456", chat_type="dm", user_id="peer_bot",
        user_name="Peer Bot", is_bot=True,
    )

    assert runner._is_user_authorized(source) is False
    monkeypatch.setenv("MATTERMOST_ALLOW_BOTS", "mentions")
    assert runner._is_user_authorized(source) is True

class TestMattermostProgressRouting:
    def test_root_post_progress_uses_triggering_post_as_thread_root(self):
        """Root-channel mentions have no source.thread_id, but progress must thread."""
        from gateway.run import _mattermost_progress_thread_route

        thread_id, reply_to = _mattermost_progress_thread_route(
            source_thread_id=None,
            event_message_id="root_post",
        )

        assert thread_id == "root_post"
        assert reply_to == "root_post"

    def test_reply_progress_preserves_existing_root_and_reply_anchor(self):
        from gateway.run import _mattermost_progress_thread_route

        thread_id, reply_to = _mattermost_progress_thread_route(
            source_thread_id="thread_root",
            event_message_id="reply_post",
        )

        assert thread_id == "thread_root"
        assert reply_to == "reply_post"


class TestMattermostAutoThreadRootHeading:
    def setup_method(self):
        self.adapter = _make_adapter()
        self.adapter._bot_user_id = "bot_user_id"
        self.adapter.config.extra["auto_thread_root_heading"] = True
        self.adapter.handle_message = AsyncMock()

    def _reply_event(self, message="Follow-up reply", *, channel_type="O", channel_id="chan_456"):
        post_data = {
            "id": "reply_post",
            "root_id": "root_post",
            "user_id": "user_123",
            "channel_id": channel_id,
            "message": message,
        }
        return {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),
                "channel_type": channel_type,
                "sender_name": "@alice",
            },
        }

    def test_detects_existing_markdown_heading(self):
        assert self.adapter._has_markdown_heading("### Proper title\n\nBody") is True
        assert self.adapter._has_markdown_heading("body without heading") is False
        assert self.adapter._has_markdown_heading("\n\n# Title") is True

    def test_detects_bilingual_heading_title(self):
        assert self.adapter._heading_title_is_bilingual("出貨延遲檢討 / Shipping Delay Review") is True
        assert self.adapter._heading_title_is_bilingual("Shipping Delay Review / 出貨延遲檢討") is True
        assert self.adapter._heading_title_is_bilingual("PD One 測試") is False
        assert self.adapter._heading_title_is_bilingual("Shipping Delay Review") is False

    @pytest.mark.asyncio
    async def test_existing_heading_utility_output_must_preserve_source_text(self):
        class _Message:
            content = "Rewritten Thread Title / 改寫後標題"

        class _Choice:
            message = _Message()

        class _Response:
            choices = [_Choice()]

        with patch("plugins.platforms.mattermost.adapter.async_call_llm", new=AsyncMock(return_value=_Response())) as llm:
            title = await self.adapter._generate_thread_root_heading_title(
                "## Existing Thread Title\n\nBody",
                "reply",
                existing_heading_title="Existing Thread Title",
            )

        assert title is None
        llm.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_title_generation_failure_skips_heading(self):
        with patch(
            "plugins.platforms.mattermost.adapter.async_call_llm",
            new=AsyncMock(side_effect=RuntimeError("title api down")),
        ):
            title = await self.adapter._generate_thread_root_heading_title(
                "Can someone look at this?",
                "I can help",
            )

        assert title is None

    @pytest.mark.asyncio
    async def test_empty_utility_response_skips_heading(self):
        class _Message:
            content = ""

        class _Choice:
            message = _Message()

        class _Response:
            choices = [_Choice()]

        with patch(
            "plugins.platforms.mattermost.adapter.async_call_llm",
            new=AsyncMock(return_value=_Response()),
        ):
            title = await self.adapter._generate_thread_root_heading_title(
                "Can someone look at this?",
                "I can help",
            )

        assert title is None

    @pytest.mark.asyncio
    async def test_existing_heading_accepts_utility_translation_that_preserves_source_text(self):
        class _Message:
            content = "Existing Thread Title / 既有討論標題"

        class _Choice:
            message = _Message()

        class _Response:
            choices = [_Choice()]

        with patch("plugins.platforms.mattermost.adapter.async_call_llm", new=AsyncMock(return_value=_Response())):
            title = await self.adapter._generate_thread_root_heading_title(
                "## Existing Thread Title\n\nBody",
                "reply",
                existing_heading_title="Existing Thread Title",
            )

        assert title == "Existing Thread Title / 既有討論標題"

    @pytest.mark.asyncio
    async def test_thread_reply_adds_heading_before_mention_gate(self):
        self.adapter._api_get = AsyncMock(return_value={
            "id": "root_post",
            "message": "Can someone look at this?",
            "delete_at": 0,
        })
        self.adapter._generate_thread_root_heading_title = AsyncMock(return_value="出貨延遲檢討 / Shipping Delay Review")
        self.adapter._api_put = AsyncMock(return_value={"id": "root_post"})

        await self.adapter._handle_ws_event(self._reply_event("I can help"))

        self.adapter._api_put.assert_awaited_once_with(
            "posts/root_post/patch",
            {"message": "##### 出貨延遲檢討 / Shipping Delay Review\n\nCan someone look at this?"},
        )
        # No @mention in the reply, so the normal agent path should still be skipped.
        assert self.adapter.handle_message.call_count == 0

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

        await self.adapter._handle_ws_event(
            self._reply_event("sure", channel_type="D", channel_id="dm_chan_1"),
        )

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

    @pytest.mark.asyncio
    async def test_own_thread_reply_adds_heading_but_does_not_reenter_agent(self):
        self.adapter._api_get = AsyncMock(return_value={
            "id": "root_post",
            "message": "Untitled user question",
            "delete_at": 0,
        })
        self.adapter._generate_thread_root_heading_title = AsyncMock(return_value="使用者問題 / User Question")
        self.adapter._api_put = AsyncMock(return_value={"id": "root_post"})
        event = self._reply_event("PD One answer")
        post = json.loads(event["data"]["post"])
        post["id"] = "bot_reply_post"
        post["user_id"] = "bot_user_id"
        event["data"]["post"] = json.dumps(post)
        event["data"]["sender_name"] = "@pd_one_bot"

        await self.adapter._handle_ws_event(event)

        self.adapter._api_put.assert_awaited_once_with(
            "posts/root_post/patch",
            {"message": "##### 使用者問題 / User Question\n\nUntitled user question"},
        )
        assert self.adapter.handle_message.call_count == 0

    @pytest.mark.asyncio
    async def test_thread_reply_updates_existing_non_bilingual_heading(self):
        self.adapter._api_get = AsyncMock(return_value={
            "id": "root_post",
            "message": "## Existing Thread Title\n\nBody",
            "delete_at": 0,
        })
        self.adapter._generate_thread_root_heading_title = AsyncMock(return_value="Existing Thread Title / 既有討論標題")
        self.adapter._api_put = AsyncMock(return_value={"id": "root_post"})

        await self.adapter._handle_ws_event(self._reply_event("another reply"))

        self.adapter._generate_thread_root_heading_title.assert_awaited_once_with(
            "## Existing Thread Title\n\nBody",
            "another reply",
            existing_heading_title="Existing Thread Title",
        )
        self.adapter._api_put.assert_awaited_once_with(
            "posts/root_post/patch",
            {"message": "## Existing Thread Title / 既有討論標題\n\nBody"},
        )

    @pytest.mark.asyncio
    async def test_thread_reply_skips_root_that_already_has_bilingual_heading(self):
        self.adapter._api_get = AsyncMock(return_value={
            "id": "root_post",
            "message": "## 既有討論標題 / Existing Thread Title\n\nBody",
            "delete_at": 0,
        })
        self.adapter._generate_thread_root_heading_title = AsyncMock(return_value="Ignored Title")
        self.adapter._api_put = AsyncMock(return_value={"id": "root_post"})

        await self.adapter._handle_ws_event(self._reply_event("another reply"))

        self.adapter._generate_thread_root_heading_title.assert_not_awaited()
        self.adapter._api_put.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_thread_reply_skips_when_disabled(self):
        self.adapter.config.extra["auto_thread_root_heading"] = False
        self.adapter._api_get = AsyncMock(return_value={"message": "Root"})
        self.adapter._api_put = AsyncMock(return_value={"id": "root_post"})

        await self.adapter._handle_ws_event(self._reply_event("another reply"))

        self.adapter._api_get.assert_not_awaited()
        self.adapter._api_put.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_thread_reply_skips_configured_disabled_channel(self):
        self.adapter.config.extra["auto_thread_root_heading_disabled_channels"] = ["chan_456"]
        self.adapter._api_get = AsyncMock(return_value={"message": "Root"})
        self.adapter._api_put = AsyncMock(return_value={"id": "root_post"})

        await self.adapter._handle_ws_event(self._reply_event("another reply"))

        self.adapter._api_get.assert_not_awaited()
        self.adapter._api_put.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_thread_reply_skips_patch_when_title_generation_fails(self):
        self.adapter._api_get = AsyncMock(return_value={
            "id": "root_post",
            "message": "Can someone look at this?",
            "delete_at": 0,
        })
        self.adapter._generate_thread_root_heading_title = AsyncMock(return_value=None)
        self.adapter._api_put = AsyncMock(return_value={"id": "root_post"})

        await self.adapter._handle_ws_event(self._reply_event("I can help"))

        self.adapter._generate_thread_root_heading_title.assert_awaited_once()
        self.adapter._api_put.assert_not_awaited()


class TestMattermostMentionTranslation:
    @pytest.mark.asyncio
    async def test_appends_utility_translation_when_enabled(self):
        adapter = _make_adapter()
        adapter.config.extra["auto_translate_mentioned_channel_messages"] = True
        adapter._generate_mention_translation = AsyncMock(return_value="請檢查今天的排程。")
        adapter._api_put = AsyncMock(return_value={"id": "post123"})
        post = {"id": "post123", "message": "@pd-one please check today's schedule."}

        await adapter._maybe_append_mention_translation(
            post,
            has_mention=True,
            channel_type_raw="O",
        )

        adapter._api_put.assert_awaited_once()
        path, payload = adapter._api_put.await_args.args
        assert path == "posts/post123/patch"
        assert "**Translation / 翻譯 (utility-agent):**" in payload["message"]
        assert "請檢查今天的排程。" in payload["message"]
        assert post["message"] == payload["message"]

    @pytest.mark.asyncio
    async def test_skips_dm_and_existing_translation_marker(self):
        adapter = _make_adapter()
        adapter.config.extra["auto_translate_mentioned_channel_messages"] = True
        adapter._generate_mention_translation = AsyncMock(return_value="translation")
        adapter._api_put = AsyncMock(return_value={"id": "post123"})

        await adapter._maybe_append_mention_translation(
            {"id": "post123", "message": "@pd-one hello"},
            has_mention=True,
            channel_type_raw="D",
        )
        await adapter._maybe_append_mention_translation(
            {"id": "post124", "message": "@pd-one hello\n\n**Translation / 翻譯 (utility-agent):**\n你好"},
            has_mention=True,
            channel_type_raw="O",
        )

        adapter._generate_mention_translation.assert_not_awaited()
        adapter._api_put.assert_not_awaited()

    def test_mixed_chinese_heading_with_english_instructions_targets_chinese(self):
        adapter = _make_adapter()
        message = (
            "#### 2026/06/15 邱老師面談（商周） / 2026/06/15 Interview with Teacher Chiu (Business Weekly)\n\n"
            "@pd_one_bot Transcribe this meeting consisting of two recordings, and provide a bilingual meeting report."
        )

        assert adapter._mention_translation_target_language(message) == "Traditional Chinese"

    @pytest.mark.asyncio
    async def test_mention_translation_prompt_warns_not_to_keep_english_instructions(self):
        adapter = _make_adapter()

        class _Message:
            content = "#### 2026/06/15 邱老師面談（商周）\n\n@pd_one_bot 請轉錄這場由兩段錄音組成的會議。"

        class _Choice:
            message = _Message()

        class _Response:
            choices = [_Choice()]

        message = (
            "#### 2026/06/15 邱老師面談（商周） / 2026/06/15 Interview with Teacher Chiu (Business Weekly)\n\n"
            "@pd_one_bot Transcribe this meeting consisting of two recordings, and provide a bilingual meeting report."
        )
        with patch("plugins.platforms.mattermost.adapter.async_call_llm", new=AsyncMock(return_value=_Response())) as llm:
            translated = await adapter._generate_mention_translation(message)

        assert "請轉錄" in translated
        call = llm.await_args.kwargs
        prompt_text = "\n".join(m["content"] for m in call["messages"])
        assert "into Traditional Chinese" in prompt_text
        assert "do not leave English instructions in English just because the heading contains Chinese" in prompt_text

    def test_yaml_bridge_exports_mention_translation_env(self, monkeypatch):
        from plugins.platforms.mattermost.adapter import _apply_yaml_config

        monkeypatch.delenv("MATTERMOST_AUTO_TRANSLATE_MENTIONED_CHANNEL_MESSAGES", raising=False)
        _apply_yaml_config({}, {"auto_translate_mentioned_channel_messages": True})

        assert os.environ["MATTERMOST_AUTO_TRANSLATE_MENTIONED_CHANNEL_MESSAGES"] == "true"

    def test_yaml_bridge_exports_ignored_channels_env(self, monkeypatch):
        from plugins.platforms.mattermost.adapter import _apply_yaml_config

        monkeypatch.delenv("MATTERMOST_IGNORED_CHANNELS", raising=False)
        _apply_yaml_config({}, {"ignored_channels": ["chanA", "chanB"]})

        assert os.environ["MATTERMOST_IGNORED_CHANNELS"] == "chanA,chanB"


# ---------------------------------------------------------------------------
# Offline backfill (mentions + no-mention-required channels)
# ---------------------------------------------------------------------------

class TestMattermostOfflineBackfill:
    """Regression coverage for MattermostAdapter._run_backfill_once."""

    NOW_MS = 1_700_000_000_000  # fixed epoch for lookback math

    def _adapter(self, extra=None):
        from plugins.platforms.mattermost.adapter import MattermostAdapter
        merged = {"url": "https://mm.example.com", **(extra or {})}
        adapter = MattermostAdapter(PlatformConfig(enabled=True, token="test-token", extra=merged))
        adapter._bot_user_id = "bot_user_id"
        adapter._bot_username = "hermes-bot"
        adapter._backfill_restart_window_checked = True
        adapter._thread_has_bot_reply_after = AsyncMock(return_value=False)
        adapter._handle_ws_event = AsyncMock()
        return adapter

    def _open_window(self, adapter, *, start_ms=None, end_ms=None):
        start_ms = start_ms if start_ms is not None else (self.NOW_MS - 20 * 60_000)
        end_ms = end_ms if end_ms is not None else self.NOW_MS
        adapter._open_backfill_offline_window(start_ms, end_ms)

    def _posts_payload(self, posts):
        order = [p["id"] for p in posts]
        posts_map = {p["id"]: p for p in posts}
        return {"order": order, "posts": posts_map}

    @pytest.mark.asyncio
    async def test_connected_without_offline_window_does_not_fetch(self, monkeypatch):
        adapter = self._adapter()
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        adapter._ws_session_connected = True

        async def _fail_fetch(*_args, **_kwargs):
            raise AssertionError("no REST history fetch while connected without an offline window")

        adapter._api_get = AsyncMock(side_effect=_fail_fetch)
        adapter._api_post = AsyncMock(side_effect=_fail_fetch)
        assert await adapter._run_backfill_once() == 0

    @pytest.mark.asyncio
    async def test_restart_with_no_online_state_does_not_fetch(self, monkeypatch, tmp_path):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        adapter = self._adapter()
        adapter._backfill_restart_window_checked = False

        async def _fail_fetch(*_args, **_kwargs):
            raise AssertionError("missing online state must not scan history")

        adapter._api_get = AsyncMock(side_effect=_fail_fetch)
        adapter._api_post = AsyncMock(side_effect=_fail_fetch)
        assert await adapter._run_backfill_once() == 0
        assert adapter._backfill_offline_window is None

    @pytest.mark.asyncio
    async def test_restart_window_uses_persisted_gap_not_six_hours(self, monkeypatch, tmp_path):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        adapter = self._adapter()
        adapter._backfill_restart_window_checked = False
        last_online = self.NOW_MS - 20 * 60_000
        state_path = tmp_path / "state"
        state_path.mkdir(parents=True)
        (state_path / "mattermost-backfill-online.json").write_text(
            json.dumps({"last_online_ms": last_online, "reason": "connected"}), encoding="utf-8"
        )
        captured_since = {}

        async def _api_get(path, params=None):
            if path == "users/me/teams":
                return []
            if path == "users/me/channels":
                return []
            if path.startswith("channels/") and path.endswith("/posts"):
                captured_since["since"] = (params or {}).get("since")
            return {"order": [], "posts": {}}

        adapter._api_get = AsyncMock(side_effect=_api_get)
        adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})
        await adapter._run_backfill_once()
        adapter._try_open_restart_backfill_window()
        assert adapter._backfill_offline_window is not None
        window_start, _window_end = adapter._backfill_offline_window
        assert window_start == last_online - 60_000
        assert window_start > self.NOW_MS - int(adapter._backfill_unreplied_lookback_seconds * 1000)

    @pytest.mark.asyncio
    async def test_restart_window_clamped_to_six_hour_lookback(self, monkeypatch, tmp_path):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        adapter = self._adapter()
        adapter._backfill_restart_window_checked = False
        lookback_ms = int(adapter._backfill_unreplied_lookback_seconds * 1000)
        stale_online = self.NOW_MS - lookback_ms - 3_600_000
        state_path = tmp_path / "state"
        state_path.mkdir(parents=True)
        (state_path / "mattermost-backfill-online.json").write_text(
            json.dumps({"last_online_ms": stale_online, "reason": "connected"}), encoding="utf-8"
        )
        adapter._api_get = AsyncMock(return_value=[])
        adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})
        await adapter._run_backfill_once()
        adapter._try_open_restart_backfill_window()
        assert adapter._backfill_offline_window is not None
        window_start, _ = adapter._backfill_offline_window
        assert window_start == self.NOW_MS - lookback_ms

    @pytest.mark.asyncio
    async def test_dm_without_mention_is_replayed(self, monkeypatch):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        adapter = self._adapter()
        recent_ms = self.NOW_MS - 5 * 60_000
        self._open_window(adapter)
        adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})
        adapter._api_get = AsyncMock(side_effect=lambda path, params=None: (
            [{"id": "team_1"}] if path == "users/me/teams" else
            [{"id": "dm_chan", "type": "D"}] if path == "users/me/channels" else
            self._posts_payload([{
                "id": "dm_post", "user_id": "user_123", "channel_id": "dm_chan",
                "message": "hello without mention", "create_at": recent_ms, "delete_at": 0,
            }])
        ))

        count = await adapter._run_backfill_once()

        assert count == 1
        event = adapter._handle_ws_event.await_args.args[0]
        assert event["data"]["channel_type"] == "D"
        assert json.loads(event["data"]["post"])["id"] == "dm_post"

    @pytest.mark.asyncio
    async def test_free_response_channel_without_mention_is_replayed(self, monkeypatch):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        adapter = self._adapter({"free_response_channels": ["free_chan"]})
        recent_ms = self.NOW_MS - 5 * 60_000
        self._open_window(adapter)

        async def _api_get(path, params=None):
            if path == "users/me/teams":
                return []
            if path == "users/me/channels":
                return [{"id": "free_chan", "type": "O"}]
            if path == "channels/free_chan/posts":
                return self._posts_payload([{
                    "id": "free_post", "user_id": "user_123", "channel_id": "free_chan",
                    "message": "status update", "create_at": recent_ms, "delete_at": 0,
                }])
            return {}

        adapter._api_get = AsyncMock(side_effect=_api_get)
        adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})

        assert await adapter._run_backfill_once() == 1
        post = json.loads(adapter._handle_ws_event.await_args.args[0]["data"]["post"])
        assert post["id"] == "free_post"

    @pytest.mark.asyncio
    async def test_mention_required_channel_is_not_fetched(self, monkeypatch):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        adapter = self._adapter({"require_mention": True})
        self._open_window(adapter)
        adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})

        async def _api_get(path, params=None):
            if path == "users/me/teams":
                return []
            if path == "users/me/channels":
                return [{"id": "gated_chan", "type": "O"}]
            if path.startswith("channels/"):
                raise AssertionError(f"mention-required channel must not be fetched: {path}")
            return []

        adapter._api_get = AsyncMock(side_effect=_api_get)
        assert await adapter._run_backfill_once() == 0
        assert adapter._handle_ws_event.await_count == 0

    @pytest.mark.asyncio
    async def test_post_outside_offline_window_is_not_replayed(self, monkeypatch):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        adapter = self._adapter()
        window_start = self.NOW_MS - 30 * 60_000
        self._open_window(adapter, start_ms=window_start)
        before_window_ms = window_start - 60_000

        async def _api_get(path, params=None):
            if path == "users/me/teams":
                return []
            if path == "users/me/channels":
                return [{"id": "dm_chan", "type": "D"}]
            if path == "channels/dm_chan/posts":
                return self._posts_payload([{
                    "id": "old_dm", "user_id": "user_123", "channel_id": "dm_chan",
                    "message": "stale", "create_at": before_window_ms, "delete_at": 0,
                }])
            return {}

        adapter._api_get = AsyncMock(side_effect=_api_get)
        adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})

        assert await adapter._run_backfill_once() == 0
        assert adapter._handle_ws_event.await_count == 0

    @pytest.mark.asyncio
    async def test_post_with_later_bot_reply_is_not_replayed(self, monkeypatch):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        adapter = self._adapter()
        recent_ms = self.NOW_MS - 5 * 60_000
        self._open_window(adapter)
        adapter._thread_has_bot_reply_after = AsyncMock(return_value=True)

        async def _api_get(path, params=None):
            if path == "users/me/teams":
                return []
            if path == "users/me/channels":
                return [{"id": "dm_chan", "type": "D"}]
            if path == "channels/dm_chan/posts":
                return self._posts_payload([{
                    "id": "answered", "user_id": "user_123", "channel_id": "dm_chan",
                    "message": "already handled", "create_at": recent_ms, "delete_at": 0,
                }])
            return {}

        adapter._api_get = AsyncMock(side_effect=_api_get)
        adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})

        assert await adapter._run_backfill_once() == 0
        assert adapter._handle_ws_event.await_count == 0

    @pytest.mark.asyncio
    async def test_mention_search_replay_still_works(self, monkeypatch):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        adapter = self._adapter()
        recent_ms = self.NOW_MS - 5 * 60_000
        self._open_window(adapter)
        mention_post = {
            "id": "mention_post", "user_id": "user_123", "channel_id": "gated_chan",
            "message": "@hermes-bot need help", "create_at": recent_ms, "delete_at": 0,
        }

        async def _api_post(path, payload):
            if path.endswith("/posts/search"):
                return self._posts_payload([mention_post])
            return {}

        async def _api_get(path, params=None):
            if path == "users/me/teams":
                return [{"id": "team_1"}]
            if path == "users/me/channels":
                return [{"id": "gated_chan", "type": "O"}]
            if path == "channels/gated_chan":
                return {"id": "gated_chan", "type": "O"}
            if path.startswith("channels/gated_chan/posts"):
                raise AssertionError("mention-only channel history must not be list-fetched")
            return {}

        adapter._api_get = AsyncMock(side_effect=_api_get)
        adapter._api_post = AsyncMock(side_effect=_api_post)

        assert await adapter._run_backfill_once() == 1
        post = json.loads(adapter._handle_ws_event.await_args.args[0]["data"]["post"])
        assert post["id"] == "mention_post"

    @pytest.mark.asyncio
    async def test_ws_disconnect_reconnect_scans_gap_then_stops(self, monkeypatch):
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        adapter = self._adapter()
        gap_start = self.NOW_MS - 5 * 60_000
        disconnect_ms = self.NOW_MS - 2 * 60_000
        recent_ms = self.NOW_MS - 90_000
        adapter._disconnect_started_ms = disconnect_ms

        async def _api_get(path, params=None):
            if path == "users/me/teams":
                return []
            if path == "users/me/channels":
                return [{"id": "dm_chan", "type": "D"}]
            if path == "channels/dm_chan/posts":
                return self._posts_payload([{
                    "id": "gap_dm", "user_id": "user_123", "channel_id": "dm_chan",
                    "message": "during outage", "create_at": recent_ms, "delete_at": 0,
                }])
            return {}

        adapter._api_get = AsyncMock(side_effect=_api_get)
        adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})
        adapter._ws_session_connected = True
        adapter._open_backfill_offline_window(gap_start, self.NOW_MS)

        assert await adapter._run_backfill_once() == 1
        assert adapter._backfill_offline_window is None

        async def _fail_fetch(*_args, **_kwargs):
            raise AssertionError("closed window must not fetch on next poll")

        adapter._api_get = AsyncMock(side_effect=_fail_fetch)
        adapter._api_post = AsyncMock(side_effect=_fail_fetch)
        adapter._ws_session_connected = True
        assert await adapter._run_backfill_once() == 0

    @pytest.mark.asyncio
    async def test_restart_delivers_gap_post_once_and_a_new_process_does_not_repeat_it(
        self, monkeypatch, tmp_path,
    ):
        """Downtime catch-up delivers a missed post once, including across a process restart."""
        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        last_online = self.NOW_MS - 20 * 60_000
        post_ms = self.NOW_MS - 10 * 60_000
        writer = self._adapter()
        writer._persist_backfill_online_ms(last_online, "disconnect")

        def _wire(adapter):
            adapter._backfill_restart_window_checked = False
            adapter._ws_session_connected = True
            adapter._thread_has_bot_reply_after = AsyncMock(return_value=False)
            adapter._handle_ws_event = AsyncMock()

            async def _api_get(path, params=None):
                if path == "users/me/teams":
                    return []
                if path == "users/me/channels":
                    return [{"id": "dm_chan", "type": "D"}]
                if path == "channels/dm_chan/posts":
                    return self._posts_payload([{
                        "id": "gap_dm",
                        "user_id": "user_123",
                        "channel_id": "dm_chan",
                        "message": "sent while the bot was down",
                        "create_at": post_ms,
                        "delete_at": 0,
                    }])
                return {}

            adapter._api_get = AsyncMock(side_effect=_api_get)
            adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})

        _wire(writer)
        assert await writer._run_backfill_once() == 1
        assert json.loads(writer._handle_ws_event.await_args.args[0]["data"]["post"])["id"] == "gap_dm"
        writer._ws_session_connected = False
        assert await writer._run_backfill_once() == 0

        restarted = self._adapter()
        _wire(restarted)
        assert await restarted._run_backfill_once() == 0
        restarted._handle_ws_event.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_page_cap_continues_with_before_cursor(self, monkeypatch):
        from plugins.platforms.mattermost.adapter import _BACKFILL_MAX_CHANNEL_PAGES

        monkeypatch.setattr(time, "time", lambda: self.NOW_MS / 1000)
        adapter = self._adapter()
        self._open_window(adapter)
        per_page = adapter._backfill_per_page
        full_page = per_page
        channel_id = "busy_chan"

        def _post(post_id, created_ms):
            return {
                "id": post_id,
                "user_id": "user_123",
                "channel_id": channel_id,
                "message": "busy",
                "create_at": created_ms,
                "delete_at": 0,
            }

        fetch_calls: list[dict] = []

        async def _api_get(path, params=None):
            if path == "users/me/teams":
                return []
            if path == "users/me/channels":
                return [{"id": channel_id, "type": "D"}]
            if path == f"channels/{channel_id}/posts":
                fetch_calls.append(dict(params or {}))
                page_idx = len(fetch_calls) - 1
                order = [f"p{page_idx}_{i}" for i in range(full_page)]
                posts = {
                    pid: _post(pid, self.NOW_MS - 60_000 - page_idx * 1_000 - i)
                    for i, pid in enumerate(order)
                }
                return {"order": order, "posts": posts}
            return {}

        adapter._api_get = AsyncMock(side_effect=_api_get)
        adapter._api_post = AsyncMock(return_value={"order": [], "posts": {}})

        await adapter._run_backfill_once()
        assert len(fetch_calls) == _BACKFILL_MAX_CHANNEL_PAGES
        assert adapter._backfill_offline_window is not None
        assert "before" not in fetch_calls[0]
        oldest_id = f"p{_BACKFILL_MAX_CHANNEL_PAGES - 1}_{full_page - 1}"
        assert adapter._backfill_channel_before[channel_id] == oldest_id

        first_call_second_cycle = len(fetch_calls)
        await adapter._run_backfill_once()
        assert fetch_calls[first_call_second_cycle].get("before") == oldest_id


# ---------------------------------------------------------------------------
# Backfill online state file (mkdir + self-heal)
# ---------------------------------------------------------------------------

class TestMattermostBackfillOnlineStatePersist:
    """Regression: state file path must be a file, not a directory."""

    def test_persist_writes_json_file_under_hermes_home(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        adapter = _make_adapter()
        adapter._persist_backfill_online_ms(1_700_000_000_000, "connected")
        path = tmp_path / "state" / "mattermost-backfill-online.json"
        assert path.is_file()
        assert not path.is_dir()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["last_online_ms"] == 1_700_000_000_000
        assert data["reason"] == "connected"

    def test_persist_heals_empty_preexisting_directory(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        state_dir = tmp_path / "state"
        state_dir.mkdir(parents=True)
        bogus = state_dir / "mattermost-backfill-online.json"
        bogus.mkdir()
        adapter = _make_adapter()
        adapter._persist_backfill_online_ms(42, "disconnect")
        assert bogus.is_file()
        assert json.loads(bogus.read_text(encoding="utf-8"))["last_online_ms"] == 42

    def test_persist_skips_non_empty_preexisting_directory(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        state_dir = tmp_path / "state"
        state_dir.mkdir(parents=True)
        bogus = state_dir / "mattermost-backfill-online.json"
        bogus.mkdir()
        (bogus / "stale.txt").write_text("leave me", encoding="utf-8")
        adapter = _make_adapter()
        with caplog.at_level("WARNING"):
            adapter._persist_backfill_online_ms(99, "connected")
        assert bogus.is_dir()
        assert (bogus / "stale.txt").read_text(encoding="utf-8") == "leave me"
        assert any("non-empty directory" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# Mention repair (empty @mention thread reply replays same-author prior post)
# ---------------------------------------------------------------------------

class TestMattermostMentionRepairOnEmptyReply:
    def setup_method(self):
        self.adapter = _make_adapter()
        self.adapter._bot_user_id = "bot_user_id"
        self.adapter._bot_username = "hermes-bot"
        self.adapter.config.extra["auto_thread_root_heading"] = False
        self.adapter.handle_message = AsyncMock()
        self.adapter._download_attachments = AsyncMock(return_value=([], []))
        self.adapter._fetch_thread_context = AsyncMock(return_value=(None, [], []))

    def _thread_post(
        self,
        post_id: str,
        *,
        user_id="user_123",
        message="What is the schedule today?",
        create_at: int = 0,
        root_id: str = "",
        **extra,
    ):
        return {
            "id": post_id,
            "root_id": root_id,
            "user_id": user_id,
            "channel_id": "chan_456",
            "message": message,
            "delete_at": 0,
            "file_ids": [],
            "create_at": create_at,
            **extra,
        }

    def _thread_payload(self, *posts):
        posts_by_id = {p["id"]: p for p in posts}
        order = sorted(posts_by_id, key=lambda pid: int(posts_by_id[pid].get("create_at") or 0))
        return {"order": order, "posts": posts_by_id}

    def _mention_only_reply_event(self, message="@hermes-bot", *, post_id="repair_reply", create_at=400):
        post_data = self._thread_post(
            post_id,
            message=message,
            create_at=create_at,
            root_id="root_post",
        )
        return {
            "event": "posted",
            "data": {
                "post": json.dumps(post_data),
                "channel_type": "O",
                "sender_name": "@alice",
            },
        }

    def _root_post(self, *, user_id="user_123", message="What is the schedule today?", create_at=100, **extra):
        return self._thread_post(
            "root_post",
            user_id=user_id,
            message=message,
            create_at=create_at,
            **extra,
        )

    def _mock_thread_api(self, thread_payload):
        self.adapter._api_get = AsyncMock(return_value=thread_payload)

    @pytest.mark.asyncio
    async def test_flag_off_ignores_empty_mention_reply(self, monkeypatch):
        monkeypatch.delenv("MATTERMOST_MENTION_REPAIR_ON_EMPTY_REPLY", raising=False)
        monkeypatch.setenv("PD_ONE_POLICY_BRIDGE", "false")
        root = self._root_post()
        self._mock_thread_api(self._thread_payload(
            root,
            self._thread_post("repair_reply", message="@hermes-bot", create_at=200, root_id="root_post"),
        ))

        await self.adapter._handle_ws_event(self._mention_only_reply_event())

        assert self.adapter.handle_message.call_count == 0

    @pytest.mark.asyncio
    async def test_flag_on_processes_same_author_root(self, monkeypatch):
        monkeypatch.setenv("MATTERMOST_MENTION_REPAIR_ON_EMPTY_REPLY", "true")
        monkeypatch.setenv("PD_ONE_POLICY_BRIDGE", "false")
        root = self._root_post()
        self._mock_thread_api(self._thread_payload(
            root,
            self._thread_post("repair_reply", message="@hermes-bot", create_at=200, root_id="root_post"),
        ))

        await self.adapter._handle_ws_event(self._mention_only_reply_event())

        assert self.adapter.handle_message.await_count == 1
        msg_event = self.adapter.handle_message.await_args.args[0]
        assert msg_event.text == root["message"]
        assert msg_event.source.thread_id == "root_post"
        assert msg_event.message_id == "root_post"

    @pytest.mark.asyncio
    async def test_selects_latest_prior_same_author_reply_when_not_root(self, monkeypatch):
        monkeypatch.setenv("MATTERMOST_MENTION_REPAIR_ON_EMPTY_REPLY", "true")
        monkeypatch.setenv("PD_ONE_POLICY_BRIDGE", "false")
        root = self._root_post(user_id="other_user", message="thread starter", create_at=100)
        earlier = self._thread_post(
            "user_reply_early",
            message="first forgotten question",
            create_at=200,
            root_id="root_post",
        )
        selected = self._thread_post(
            "user_reply_late",
            message="latest forgotten question",
            create_at=300,
            root_id="root_post",
            file_ids=["file_abc"],
        )
        mention = self._thread_post(
            "repair_reply",
            message="@hermes-bot",
            create_at=400,
            root_id="root_post",
        )
        self._mock_thread_api(self._thread_payload(root, earlier, selected, mention))

        await self.adapter._handle_ws_event(self._mention_only_reply_event())

        assert self.adapter.handle_message.await_count == 1
        msg_event = self.adapter.handle_message.await_args.args[0]
        assert msg_event.text == "latest forgotten question"
        assert msg_event.message_id == "user_reply_late"
        assert msg_event.source.thread_id == "root_post"

    @pytest.mark.asyncio
    async def test_intervening_other_author_posts_are_not_selected(self, monkeypatch):
        monkeypatch.setenv("MATTERMOST_MENTION_REPAIR_ON_EMPTY_REPLY", "true")
        monkeypatch.setenv("PD_ONE_POLICY_BRIDGE", "false")
        root = self._root_post(user_id="other_user", create_at=100)
        user_reply = self._thread_post(
            "user_reply",
            message="forgotten without mention",
            create_at=200,
            root_id="root_post",
        )
        other_reply = self._thread_post(
            "other_reply",
            user_id="other_user",
            message="someone else chimed in",
            create_at=250,
            root_id="root_post",
        )
        mention = self._thread_post(
            "repair_reply",
            message="@hermes-bot",
            create_at=400,
            root_id="root_post",
        )
        self._mock_thread_api(self._thread_payload(root, user_reply, other_reply, mention))

        await self.adapter._handle_ws_event(self._mention_only_reply_event())

        assert self.adapter.handle_message.await_count == 1
        msg_event = self.adapter.handle_message.await_args.args[0]
        assert msg_event.message_id == "user_reply"

    @pytest.mark.asyncio
    async def test_mentioned_prior_same_author_skipped_earlier_unmentioned_still_selected(
        self, monkeypatch,
    ):
        monkeypatch.setenv("MATTERMOST_MENTION_REPAIR_ON_EMPTY_REPLY", "true")
        monkeypatch.setenv("PD_ONE_POLICY_BRIDGE", "false")
        root = self._root_post(create_at=100)
        earlier = self._thread_post(
            "user_reply_early",
            message="still valid forgotten text",
            create_at=200,
            root_id="root_post",
        )
        mentioned = self._thread_post(
            "user_reply_mentioned",
            message="@hermes-bot follow up",
            create_at=300,
            root_id="root_post",
        )
        mention = self._thread_post(
            "repair_reply",
            message="@hermes-bot",
            create_at=400,
            root_id="root_post",
        )
        self._mock_thread_api(self._thread_payload(root, earlier, mentioned, mention))

        await self.adapter._handle_ws_event(self._mention_only_reply_event())

        assert self.adapter.handle_message.await_count == 1
        msg_event = self.adapter.handle_message.await_args.args[0]
        assert msg_event.message_id == "user_reply_early"

    @pytest.mark.asyncio
    async def test_only_prior_same_author_with_mention_does_not_dispatch(self, monkeypatch):
        monkeypatch.setenv("MATTERMOST_MENTION_REPAIR_ON_EMPTY_REPLY", "true")
        monkeypatch.setenv("PD_ONE_POLICY_BRIDGE", "false")
        root = self._root_post(user_id="other_user", create_at=100)
        mentioned = self._thread_post(
            "user_reply_mentioned",
            message="@hermes-bot only prior from me",
            create_at=200,
            root_id="root_post",
        )
        mention = self._thread_post(
            "repair_reply",
            message="@hermes-bot",
            create_at=400,
            root_id="root_post",
        )
        self._mock_thread_api(self._thread_payload(root, mentioned, mention))

        await self.adapter._handle_ws_event(self._mention_only_reply_event())

        assert self.adapter.handle_message.call_count == 0

    @pytest.mark.asyncio
    async def test_different_author_root_is_ignored(self, monkeypatch):
        monkeypatch.setenv("MATTERMOST_MENTION_REPAIR_ON_EMPTY_REPLY", "true")
        monkeypatch.setenv("PD_ONE_POLICY_BRIDGE", "false")
        root = self._root_post(user_id="other_user")
        mention = self._thread_post(
            "repair_reply",
            message="@hermes-bot",
            create_at=200,
            root_id="root_post",
        )
        self._mock_thread_api(self._thread_payload(root, mention))

        await self.adapter._handle_ws_event(self._mention_only_reply_event())

        assert self.adapter.handle_message.call_count == 0

    @pytest.mark.asyncio
    async def test_root_with_existing_mention_is_not_reprocessed_when_no_earlier_unmentioned(
        self, monkeypatch,
    ):
        monkeypatch.setenv("MATTERMOST_MENTION_REPAIR_ON_EMPTY_REPLY", "true")
        monkeypatch.setenv("PD_ONE_POLICY_BRIDGE", "false")
        root = self._root_post(message="@hermes-bot already asked", create_at=100)
        mention = self._thread_post(
            "repair_reply",
            message="@hermes-bot",
            create_at=200,
            root_id="root_post",
        )
        self._mock_thread_api(self._thread_payload(root, mention))

        await self.adapter._handle_ws_event(self._mention_only_reply_event())

        assert self.adapter.handle_message.call_count == 0

    @pytest.mark.asyncio
    async def test_bot_post_still_skipped_by_own_message_guard(self, monkeypatch):
        monkeypatch.setenv("MATTERMOST_MENTION_REPAIR_ON_EMPTY_REPLY", "true")
        monkeypatch.setenv("PD_ONE_POLICY_BRIDGE", "false")
        event = self._mention_only_reply_event()
        post = json.loads(event["data"]["post"])
        post["user_id"] = "bot_user_id"
        event["data"]["post"] = json.dumps(post)
        root = self._root_post()
        mention = self._thread_post(
            "repair_reply",
            message="@hermes-bot",
            create_at=200,
            root_id="root_post",
            user_id="bot_user_id",
        )
        self._mock_thread_api(self._thread_payload(root, mention))

        await self.adapter._handle_ws_event(event)

        assert self.adapter.handle_message.call_count == 0
