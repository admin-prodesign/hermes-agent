"""Subprocess environment builders for PD One spawns (subprocess env guard compliant)."""

from __future__ import annotations

import os
import subprocess

from terminal_backends.local import build_subprocess_env

from tools.pd_one_ops.site_config import resolve_configured_path


def pd_one_subprocess_kw(**kwargs: object) -> dict[str, object]:
    """Shared kwargs for PD One child spawns (never inherit the gateway JSON-RPC stdin)."""
    kw: dict[str, object] = {"stdin": subprocess.DEVNULL}
    kw.update(kwargs)
    return kw


def hermes_local_cli_env() -> dict[str, str]:
    """Env for PD One ``call_pd_*`` scripts that shell out to ``hermes chat``."""
    env = build_subprocess_env(scrub_secrets=False, inherit_profile_home=True)
    prefix = str(resolve_configured_path("~/.local/bin:"))
    env["PATH"] = prefix + env.get("PATH", "")
    return env


def pd_one_profile_home_env(**extra: str) -> dict[str, str]:
    """Env with routed profile home; optional overrides (e.g. scheduler / gog children)."""
    merged: dict[str, str] = {"HOME": str(resolve_configured_path("~"))}
    for key, value in extra.items():
        merged[key] = str(value)
    return build_subprocess_env(scrub_secrets=False, inherit_profile_home=True, extra=merged)


def hermes_canary_subprocess_env(*, release_root: str) -> dict[str, str]:
    """Isolated one-shot agent canary: yolo + release tree on PYTHONPATH."""
    extra: dict[str, str] = {
        "HERMES_IGNORE_RULES": "1",
        "HERMES_YOLO_MODE": "1",
    }
    env = build_subprocess_env(scrub_secrets=False, inherit_profile_home=True, extra=extra)
    if release_root:
        paths = [release_root] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
        env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths))
    return env