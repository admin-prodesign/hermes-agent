"""On-disk cursor for Mattermost offline catch-up.

``state/mattermost-backfill-online.json`` is the only record of when the bot was
last online and which posts were already handed to the gateway. A reconnect must
read that cursor before anything advances it, and must not advance it while a
catch-up window is still open.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

REPLAYED_ID_CAP = 200


def write_state(adapter: Any, updates: dict[str, Any]) -> None:
    path = adapter._ensure_backfill_online_state_dir()
    if not adapter._heal_backfill_online_state_file_path(path):
        return
    payload = adapter._load_backfill_online_state() or {}
    payload.update(updates)
    try:
        path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        adapter._backfill_last_online_persist_at = time.time()
    except OSError as exc:
        logger.warning("Mattermost: failed to persist backfill online state: %s", exc)


def persist_online_ms(adapter: Any, last_online_ms: int, reason: str) -> None:
    write_state(adapter, {"last_online_ms": int(last_online_ms), "reason": reason})


def persist_replayed_post_ids(adapter: Any) -> None:
    post_ids = list(adapter._backfill_seen_post_ids)[-REPLAYED_ID_CAP:]
    write_state(adapter, {"replayed_post_ids": post_ids})


def seed_seen_from_state(adapter: Any) -> None:
    state = adapter._load_backfill_online_state() or {}
    seen_at = time.time()
    for post_id in state.get("replayed_post_ids") or []:
        if isinstance(post_id, str) and post_id:
            adapter._backfill_seen_post_ids.setdefault(post_id, seen_at)


def ensure_restart_window(adapter: Any) -> None:
    if adapter._backfill_restart_window_checked:
        return
    adapter._backfill_restart_window_checked = True
    seed_seen_from_state(adapter)
    adapter._try_open_restart_backfill_window()


def maybe_persist_while_connected(adapter: Any) -> None:
    if not adapter._ws_session_connected or adapter._backfill_offline_window_active():
        return
    if time.time() - adapter._backfill_last_online_persist_at < adapter._backfill_interval_seconds:
        return
    persist_online_ms(adapter, int(time.time() * 1000), "connected")
