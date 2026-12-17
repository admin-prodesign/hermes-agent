"""Mattermost off-turn mention translation must bind the owning profile before Codex URL reads."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from agent import secret_scope
from agent.secret_scope import UnscopedSecretError, get_secret_str
from gateway.config import PlatformConfig
from hermes_cli.auth import DEFAULT_CODEX_BASE_URL
from hermes_cli.runtime_provider import _pool_entry_mode_and_url, pool_row_route_override


def _make_adapter():
    from plugins.platforms.mattermost.adapter import MattermostAdapter

    return MattermostAdapter(
        PlatformConfig(enabled=True, token="test-token", extra={"url": "https://mm.example.com"}),
    )


@pytest.fixture
def multiplex_launch_and_served(tmp_path, monkeypatch):
    launch = tmp_path / "launch"
    served = launch / "profiles" / "pdone"
    for home in (launch, served):
        home.mkdir(parents=True)
        (home / ".env").write_text(
            f"HERMES_CODEX_BASE_URL=https://{home.name}.example/codex\n",
            encoding="utf-8",
        )
    monkeypatch.setenv("HERMES_HOME", str(launch))
    monkeypatch.setenv("HERMES_CODEX_BASE_URL", "https://launch-process.example/codex")
    previous = secret_scope.is_multiplex_active()
    secret_scope.set_multiplex_active(True)
    try:
        yield launch, served
    finally:
        secret_scope.set_multiplex_active(previous)


@pytest.mark.asyncio
async def test_mention_translation_binds_owner_scope_before_codex_url_read(multiplex_launch_and_served):
    _launch, served = multiplex_launch_and_served
    adapter = _make_adapter()
    adapter.set_owner_profile("pdone")

    with pytest.raises(UnscopedSecretError):
        get_secret_str("HERMES_CODEX_BASE_URL")

    scope_homes: list[Path] = []
    codex_urls: list[str] = []

    @asynccontextmanager
    async def _recording_scope(profile_home: Path):
        scope_homes.append(Path(profile_home))
        token = secret_scope.set_secret_scope(
            secret_scope.build_profile_secret_scope(Path(profile_home)),
            profile_home=str(profile_home),
        )
        try:
            yield
        finally:
            secret_scope.reset_secret_scope(token)

    class _Message:
        content = "翻譯"

    class _Choice:
        message = _Message()

    class _Response:
        choices = [_Choice()]

    async def _llm(**_kwargs):
        codex_urls.append(get_secret_str("HERMES_CODEX_BASE_URL"))
        return _Response()

    with patch("gateway.run._async_profile_runtime_scope", side_effect=_recording_scope):
        with patch("plugins.platforms.mattermost.adapter.async_call_llm", new=AsyncMock(side_effect=_llm)):
            translated = await adapter._generate_mention_translation("@bot hello")

    assert translated == "翻譯"
    assert scope_homes == [served.resolve()]
    assert codex_urls == ["https://pdone.example/codex"]


@pytest.mark.asyncio
async def test_thread_root_heading_uses_the_same_owner_scope(multiplex_launch_and_served):
    _launch, served = multiplex_launch_and_served
    adapter = _make_adapter()
    adapter.set_owner_profile("pdone")
    scope_homes: list[Path] = []

    @asynccontextmanager
    async def _recording_scope(profile_home: Path):
        scope_homes.append(Path(profile_home))
        token = secret_scope.set_secret_scope({}, profile_home=str(profile_home))
        try:
            yield
        finally:
            secret_scope.reset_secret_scope(token)

    class _Message:
        content = "標題 / Title"

    class _Choice:
        message = _Message()

    class _Response:
        choices = [_Choice()]

    with patch("gateway.run._async_profile_runtime_scope", side_effect=_recording_scope):
        with patch(
            "plugins.platforms.mattermost.adapter.async_call_llm",
            new=AsyncMock(return_value=_Response()),
        ):
            title = await adapter._generate_thread_root_heading_title("root", "reply")

    assert title == "標題 / Title"
    assert scope_homes == [served.resolve()]


def test_scoped_miss_still_uses_default_codex_host(multiplex_launch_and_served):
    _launch, served = multiplex_launch_and_served
    empty_home = served.parent / "empty"
    empty_home.mkdir()
    (empty_home / ".env").write_text("MATTERMOST_TOKEN=mm\n", encoding="utf-8")

    class _Entry:
        access_token = "pool-token"
        source = "manual"
        base_url = DEFAULT_CODEX_BASE_URL

    token = secret_scope.set_secret_scope({}, profile_home=str(empty_home))
    try:
        assert pool_row_route_override("openai-codex", "") == ""
        api_mode, url = _pool_entry_mode_and_url(
            "openai-codex", _Entry(), {}, "gpt-5.3-codex", DEFAULT_CODEX_BASE_URL,
        )
    finally:
        secret_scope.reset_secret_scope(token)

    assert api_mode == "codex_responses"
    assert url == DEFAULT_CODEX_BASE_URL