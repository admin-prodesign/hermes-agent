"""Public stand-in for the host sender gate's non-admin DM denials.

The real plugin stays on the host. This stand-in uses the same public rule:
a non-admin Mattermost DM cannot use terminal, execute_code, cron, process,
or computer_use. Host tests run the same matrix against the patched plugin.
"""

from __future__ import annotations

BLOCKED = frozenset({"terminal", "execute_code", "cronjob", "cronjob_manage", "process", "process_manage", "computer_use"})


def standin_blocks(tool_name: str, *, admin: bool) -> bool:
    if admin:
        return False
    bare = str(tool_name or "").strip().split(".")[-1]
    return bare in BLOCKED
