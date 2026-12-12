"""Tests for gateway.display_config — per-platform display/verbosity resolver."""
import copy

import pytest

# ---------------------------------------------------------------------------
# Resolver: resolution order
# ---------------------------------------------------------------------------

class TestToolProgressProvenance:
    def test_winning_source_controls_mode_and_intent(self):
        from gateway.display_config import resolve_tool_progress
        from hermes_cli.plugins import discover_plugins

        discover_plugins()  # slack's "off" default ships on its PlatformEntry (display_overrides)
        cases = [
            ({}, None, ("off", False)),
            ({}, "all", ("all", True)),
            ({"tool_progress": None}, "all", ("all", True)),
            ({"platforms": {"slack": {"tool_progress": None}}}, "off", ("off", True)),
            ({"tool_progress_overrides": {"slack": None}}, "new", ("new", True)),
            ({"tool_progress": False}, "all", ("off", True)),
            ({"tool_progress": "all", "platforms": {"slack": {"tool_progress": None}}}, "off", ("all", True)),
            ({"tool_progress": "off", "tool_progress_overrides": {"slack": "new"}}, "all", ("new", True)),
            ({"tool_progress_overrides": {"slack": "off"}, "platforms": {"slack": {"tool_progress": "all"}}}, None, ("all", True)),
        ]
        for display, env, expected in cases:
            assert resolve_tool_progress({"display": display}, "slack", env) == expected

class TestResolveDisplaySetting:
    """resolve_display_setting() resolves with correct priority."""

    def test_explicit_platform_override_wins(self):
        """display.platforms.<plat>.<key> takes top priority."""
        from gateway.display_config import resolve_display_setting

        config = {
            "display": {
                "tool_progress": "all",
                "platforms": {
                    "telegram": {"tool_progress": "verbose"},
                },
            }
        }
        assert resolve_display_setting(config, "telegram", "tool_progress") == "verbose"

    def test_global_setting_when_no_platform_override(self):
        """Falls back to display.<key> when no platform override exists."""
        from gateway.display_config import resolve_display_setting

        config = {
            "display": {
                "tool_progress": "new",
                "platforms": {},
            }
        }
        assert resolve_display_setting(config, "telegram", "tool_progress") == "new"

    def test_platform_override_only_affects_that_platform(self):
        """Other platforms are unaffected by a specific platform override."""
        from gateway.display_config import resolve_display_setting

        config = {
            "display": {
                "tool_progress": "all",
                "platforms": {
                    "slack": {"tool_progress": "off"},
                },
            }
        }
        assert resolve_display_setting(config, "slack", "tool_progress") == "off"
        assert resolve_display_setting(config, "telegram", "tool_progress") == "all"

# ---------------------------------------------------------------------------
# Backward compatibility: tool_progress_overrides
# ---------------------------------------------------------------------------

class TestBackwardCompat:
    """Legacy tool_progress_overrides is still respected as a fallback."""

    def test_legacy_overrides_read(self):
        """tool_progress_overrides is read when no platforms entry exists."""
        from gateway.display_config import resolve_display_setting

        config = {
            "display": {
                "tool_progress": "all",
                "tool_progress_overrides": {
                    "signal": "off",
                    "telegram": "verbose",
                },
            }
        }
        assert resolve_display_setting(config, "signal", "tool_progress") == "off"
        assert resolve_display_setting(config, "telegram", "tool_progress") == "verbose"

# ---------------------------------------------------------------------------
# YAML normalisation
# ---------------------------------------------------------------------------

class TestYAMLNormalisation:
    """YAML 1.1 quirks (bare off → False, on → True) are handled."""

    def test_tool_progress_false_normalised_to_off(self):
        """YAML's bare `off` parses as False — normalised to 'off' string."""
        from gateway.display_config import resolve_display_setting

        config = {"display": {"tool_progress": False}}
        assert resolve_display_setting(config, "telegram", "tool_progress") == "off"

    def test_only_long_running_visibility_accepts_generic_mode(self):
        from gateway.display_config import resolve_display_setting

        config = {
            "display": {
                "platforms": {
                    "whatsapp": {
                        "thinking_progress": "generic",
                        "interim_assistant_messages": "generic",
                        "long_running_notifications": "generic",
                    }
                }
            }
        }
        assert resolve_display_setting(config, "whatsapp", "thinking_progress") is False
        assert resolve_display_setting(config, "whatsapp", "interim_assistant_messages") is False
        assert resolve_display_setting(config, "whatsapp", "long_running_notifications") == "generic"

    def test_thinking_progress_string_false_normalised_to_false(self):
        from gateway.display_config import resolve_display_setting

        config = {"display": {"platforms": {"whatsapp": {"thinking_progress": "false"}}}}
        assert resolve_display_setting(config, "whatsapp", "thinking_progress") is False

# ---------------------------------------------------------------------------
# Built-in platform defaults (tier system)
# ---------------------------------------------------------------------------


def assert_keeps_platform_display_defaults(cfg):
    """Every platform resolves every tier key (and tool_progress) exactly as with no config at all.

    Shared by every config seeder's regression test: a seeded global ``display.<key>`` beats each
    platform tier, because the gateway loader merges no DEFAULT_CONFIG (#121230)."""
    from gateway.display_config import _PLATFORM_DEFAULTS, _platform_defaults, resolve_display_setting, resolve_tool_progress
    from gateway.platform_registry import platform_registry
    from hermes_cli.plugins import discover_plugins

    # Core-only rows plus every plugin platform that declares display defaults on its PlatformEntry.
    discover_plugins()
    platforms = set(_PLATFORM_DEFAULTS) | {e.name for e in platform_registry.all_entries() if e.display_tier}
    tier_keys = {key for platform in platforms for key in _platform_defaults(platform)}
    for platform in sorted(platforms):
        assert resolve_tool_progress(cfg, platform) == resolve_tool_progress({}, platform), platform
        for key in tier_keys:
            assert resolve_display_setting(cfg, platform, key) == resolve_display_setting({}, platform, key), (
                platform, key)


class TestInstallerSeededConfigThroughGatewayResolver:
    """Regression for #121230: a fresh install copies cli-config.yaml.example to config.yaml, and the
    gateway then rendered reasoning into QQBot/Telegram/... because the template pinned a global
    ``display.show_reasoning: true`` over every platform's ``False`` default.
    """

    @staticmethod
    def _seed_like_installer(home):
        import shutil
        from pathlib import Path

        template = Path(__file__).resolve().parents[2] / "cli-config.yaml.example"
        home.mkdir(parents=True, exist_ok=True)
        shutil.copy(template, home / "config.yaml")
        return home / "config.yaml"

    def test_shipped_template_keeps_every_platform_default(self, tmp_path):
        """The installers, the Docker first boot and ``doctor --fix`` copy cli-config.yaml.example
        verbatim, so an uncommented ``display.<key>`` there becomes an explicit global value."""
        from gateway.config import Platform
        from gateway.run import _load_gateway_config, _resolve_gateway_display_bool

        seeded = _load_gateway_config(self._seed_like_installer(tmp_path / "hermes-home"))
        assert "display" in seeded  # the loader fails open to {}, which would pass vacuously

        assert_keeps_platform_display_defaults(seeded)
        # ...and through the resolver the gateway turn actually calls (same arguments as gateway/run_turn.py).
        assert _resolve_gateway_display_bool(
            seeded, "telegram", "show_reasoning", default=False, platform=Platform.TELEGRAM,
            require_platform_override_for={Platform.MATTERMOST},
        ) is False

    def test_explicit_global_opt_in_still_reaches_gateway_platforms(self, tmp_path):
        """Control: an operator who deliberately writes ``display.show_reasoning: true`` still gets it (#7148)."""
        from gateway.config import Platform
        from gateway.run import _load_gateway_config, _resolve_gateway_display_bool

        (tmp_path / "config.yaml").write_text("display:\n  show_reasoning: true\n")
        cfg = _load_gateway_config(tmp_path / "config.yaml")
        assert _resolve_gateway_display_bool(
            cfg, "telegram", "show_reasoning", default=False, platform=Platform.TELEGRAM,
            require_platform_override_for={Platform.MATTERMOST},
        ) is True


# ---------------------------------------------------------------------------
# Config migration: tool_progress_overrides → display.platforms
# ---------------------------------------------------------------------------

class TestConfigMigration:
    """Version 16 migration moves tool_progress_overrides into display.platforms."""

    def test_migration_creates_platforms_entries(self, tmp_path, monkeypatch):
        """Old overrides are migrated into display.platforms.<plat>.tool_progress."""
        import hermes_yaml as yaml

        config_path = tmp_path / "config.yaml"
        config = {
            "_config_version": 15,
            "display": {
                "tool_progress_overrides": {
                    "signal": "off",
                    "telegram": "all",
                },
            },
        }
        config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        # Re-import to pick up the new HERMES_HOME
        import importlib
        import hermes_cli.config as cfg_mod
        importlib.reload(cfg_mod)

        cfg_mod.migrate_config(interactive=False, quiet=True)
        # Re-read config
        updated = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        platforms = updated.get("display", {}).get("platforms", {})
        assert platforms.get("signal", {}).get("tool_progress") == "off"
        assert platforms.get("telegram", {}).get("tool_progress") == "all"

# ---------------------------------------------------------------------------
# Streaming per-platform (None = follow global)
# ---------------------------------------------------------------------------

class TestStreamingPerPlatform:
    """Streaming per-platform override semantics."""

    def test_explicit_false_disables(self):
        """Explicit False disables streaming for that platform."""
        from gateway.display_config import resolve_display_setting

        config = {
            "display": {
                "platforms": {"telegram": {"streaming": False}},
            }
        }
        assert resolve_display_setting(config, "telegram", "streaming") is False

# ---------------------------------------------------------------------------
# cleanup_progress — opt-in deletion of temporary progress bubbles
# ---------------------------------------------------------------------------

class TestCleanupProgress:
    """``cleanup_progress`` is off by default and resolvable per-platform."""

    def test_yaml_true_string_normalises_to_true(self):
        """String 'true'/'yes'/'on' all resolve to True."""
        from gateway.display_config import resolve_display_setting

        for val in ("true", "yes", "on", "1"):
            config = {
                "display": {
                    "platforms": {"telegram": {"cleanup_progress": val}},
                }
            }
            assert resolve_display_setting(config, "telegram", "cleanup_progress") is True, val


# ---------------------------------------------------------------------------
# Per-chat overrides: channel > platform > global > built-in default
# ---------------------------------------------------------------------------

_CHANNEL_KEYS = (
    "interim_assistant_messages",
    "long_running_notifications",
    "busy_ack_detail",
)


def _channel_display(key, *, global_value=None, platform_value=None, channels=None):
    display = {}
    if global_value is not None:
        display[key] = global_value
    platform = {}
    if platform_value is not None:
        platform[key] = platform_value
    if channels is not None:
        platform["channel_overrides"] = channels
    if platform:
        display["platforms"] = {"telegram": platform}
    return {"display": display}


class TestChannelDisplayOverrides:
    """display.platforms.<platform>.channel_overrides.<chat_id> for the three status keys."""

    @pytest.mark.parametrize("key", _CHANNEL_KEYS)
    def test_global_only(self, key):
        from gateway.display_config import resolve_display_setting

        config = _channel_display(key, global_value=False)
        assert resolve_display_setting(config, "telegram", key, chat_id="room-a") is False

    @pytest.mark.parametrize("key", _CHANNEL_KEYS)
    def test_platform_beats_global(self, key):
        from gateway.display_config import resolve_display_setting

        config = _channel_display(key, global_value=True, platform_value=False)
        assert resolve_display_setting(config, "telegram", key, chat_id="room-a") is False

    @pytest.mark.parametrize("key", _CHANNEL_KEYS)
    def test_channel_beats_platform(self, key):
        from gateway.display_config import resolve_display_setting

        config = _channel_display(
            key, global_value=False, platform_value=True,
            channels={"room-quiet": {key: False}},
        )
        assert resolve_display_setting(
            config, "telegram", key, chat_id="room-quiet",
        ) is False

    @pytest.mark.parametrize("key", _CHANNEL_KEYS)
    def test_other_channel_unaffected(self, key):
        from gateway.display_config import resolve_display_setting

        config = _channel_display(
            key, global_value=False, platform_value=True,
            channels={"room-quiet": {key: False}},
        )
        assert resolve_display_setting(
            config, "telegram", key, chat_id="room-other",
        ) is True
        assert resolve_display_setting(
            config, "telegram", key, chat_id="room-other",
        ) == resolve_display_setting(config, "telegram", key)

    @pytest.mark.parametrize("key", _CHANNEL_KEYS)
    def test_unknown_channel_keys_ignored(self, key):
        from gateway.display_config import resolve_display_setting

        config = _channel_display(
            key, global_value=False, platform_value=True,
            channels={"room-quiet": {"tool_progress": "off", "not_a_setting": False}},
        )
        config["display"]["tool_progress"] = "all"
        config["display"]["platforms"]["telegram"]["tool_progress"] = "verbose"
        assert resolve_display_setting(
            config, "telegram", key, chat_id="room-quiet",
        ) is True
        assert resolve_display_setting(
            config, "telegram", "tool_progress", chat_id="room-quiet",
        ) == "verbose"

    @pytest.mark.parametrize("key", _CHANNEL_KEYS)
    def test_chat_id_none_falls_back(self, key):
        from gateway.display_config import resolve_display_setting

        config = _channel_display(
            key, global_value=False, platform_value=True,
            channels={"room-quiet": {key: False}},
        )
        bare = _channel_display(key, global_value=False, platform_value=True)
        assert resolve_display_setting(config, "telegram", key) is True
        assert resolve_display_setting(config, "telegram", key, chat_id=None) == (
            resolve_display_setting(bare, "telegram", key)
        )

    @pytest.mark.parametrize("key", _CHANNEL_KEYS)
    def test_numeric_yaml_key_matches_string_chat_id(self, key):
        from gateway.display_config import resolve_display_setting

        config = _channel_display(
            key, platform_value=True, channels={424242: {key: False}},
        )
        assert resolve_display_setting(
            config, "telegram", key, chat_id="424242",
        ) is False
        assert resolve_display_setting(config, "telegram", key, chat_id="1") is True


def test_has_platform_display_override_sees_channel_overrides():
    from gateway.run import _has_platform_display_override

    config = {
        "display": {
            "platforms": {
                "telegram": {
                    "channel_overrides": {
                        "room-quiet": {
                            "busy_ack_detail": False,
                            "tool_progress": "off",
                        },
                    },
                },
            },
        },
    }
    assert _has_platform_display_override(
        config, "telegram", "busy_ack_detail", chat_id="room-quiet",
    ) is True
    assert _has_platform_display_override(
        config, "telegram", "busy_ack_detail", chat_id="room-other",
    ) is False
    assert _has_platform_display_override(config, "telegram", "busy_ack_detail") is False
    assert _has_platform_display_override(
        config, "telegram", "tool_progress", chat_id="room-quiet",
    ) is False
    platform_only = {
        "display": {"platforms": {"telegram": {"interim_assistant_messages": False}}},
    }
    assert _has_platform_display_override(
        platform_only, "telegram", "interim_assistant_messages",
    ) is True


def test_interim_and_busy_ack_change_only_for_overridden_chat(monkeypatch):
    """The turn surface and the busy ack read the channel layer for that chat only."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import gateway.run as gateway_run
    from gateway.platforms.base import Platform, SessionSource
    from gateway.platforms.event import MessageEvent, MessageType

    quiet, loud = "room-quiet", "room-loud"
    config = {
        "display": {
            "platforms": {
                "telegram": {
                    "interim_assistant_messages": True,
                    "long_running_notifications": True,
                    "busy_ack_detail": True,
                    "tool_progress": "all",
                    "channel_overrides": {
                        quiet: {
                            "interim_assistant_messages": False,
                            "long_running_notifications": False,
                            "busy_ack_detail": False,
                            "tool_progress": "off",
                        },
                    },
                },
            },
        },
        "onboarding": {"seen": {"busy_input_prompt": True}},
    }
    holder = {"config": config}
    monkeypatch.setattr(gateway_run, "_load_gateway_config", lambda: holder["config"])

    runner = object.__new__(gateway_run.GatewayRunner)
    runner.adapters = {Platform.TELEGRAM: SimpleNamespace(platform=Platform.TELEGRAM)}
    runner._voice_mode = {}
    runner._prefill_messages = []
    runner._ephemeral_system_prompt = ""
    runner._reasoning_config = None
    runner._provider_routing = {}
    runner._fallback_model = None
    runner._session_db = None
    runner._running_agents = {}
    runner.session_store = SimpleNamespace(_entries={}, _save=lambda: None)
    runner.hooks = SimpleNamespace(loaded_hooks=False)
    runner.config = SimpleNamespace(
        thread_sessions_per_user=False,
        group_sessions_per_user=False,
        stt_enabled=False,
    )

    def surface(chat_id):
        source = SessionSource(platform=Platform.TELEGRAM, chat_id=chat_id, chat_type="dm")
        disp = runner._run_agent_display_settings(source)
        return disp

    quiet_disp, loud_disp = surface(quiet), surface(loud)
    assert quiet_disp.interim_assistant_messages_enabled is False
    assert loud_disp.interim_assistant_messages_enabled is True
    assert quiet_disp._display_surface_mode(
        "long_running_notifications", default=True, allow_generic=True,
    ) == "off"
    assert loud_disp._display_surface_mode(
        "long_running_notifications", default=True, allow_generic=True,
    ) == "raw"
    assert quiet_disp.progress_mode == loud_disp.progress_mode == "all"

    holder["config"] = copy.deepcopy(config)
    del holder["config"]["display"]["platforms"]["telegram"]["channel_overrides"]
    plain = surface(loud)
    assert plain.interim_assistant_messages_enabled is True
    assert plain._display_surface_mode(
        "long_running_notifications", default=True, allow_generic=True,
    ) == "raw"

    holder["config"] = config
    agent = MagicMock()
    agent.get_activity_summary.return_value = {
        "api_call_count": 4,
        "max_iterations": 60,
        "current_tool": "terminal",
    }

    def ack(chat_id):
        source = SessionSource(platform=Platform.TELEGRAM, chat_id=chat_id, chat_type="dm")
        event = MessageEvent(
            text="ping", message_type=MessageType.TEXT, source=source, message_id="m1",
        )
        return runner._compose_busy_ack_message(
            event, 0.0, None, agent,
            is_steer_mode=False, is_queue_mode=False, is_redirect_mode=False,
            demoted_for_subagents=False, demoted_for_compression=False,
        )

    quiet_ack, loud_ack = ack(quiet), ack(loud)
    assert "iteration 4/60" in loud_ack
    assert "running: terminal" in loud_ack
    assert "iteration 4/60" not in quiet_ack
    assert "running: terminal" not in quiet_ack

    holder["config"] = copy.deepcopy(config)
    del holder["config"]["display"]["platforms"]["telegram"]["channel_overrides"]
    plain_ack = ack(loud)
    assert "iteration 4/60" in plain_ack
    assert ack(quiet) == plain_ack
