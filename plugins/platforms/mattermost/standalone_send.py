"""Out-of-process Mattermost REST send for cron delivery.

Lives beside the adapter so the adapter file stays within its line cap on
fork main. The adapter re-exports ``_standalone_send`` for the plugin registrar.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Optional

from gateway.platforms.base import describe_proxy_error, proxy_kwargs_for_aiohttp, resolve_proxy_url
from gateway.platforms._shared import send_error
from plugins.platforms.mattermost.hr_private_output import guard_standalone_outbound as _guard_hr_standalone


def _standalone_media_path(media: Any) -> str:
    """str, {"path": ...}, or (path, is_voice) tuple/list. send_voice uploads it."""
    if isinstance(media, dict):
        media = media.get("path")
    elif isinstance(media, (tuple, list)):
        media = media[0] if media else ""
    return os.fspath(media) if isinstance(media, (str, os.PathLike)) else ""


async def _standalone_send(pconfig, chat_id: str, message: str, *, thread_id: Optional[str] = None,
                           media_files: Optional[list] = None, force_document: bool = False) -> dict[str, Any]:
    """REST send without a live adapter. ``thread_id`` is ``root_id``; ``force_document`` is unused."""
    # Imported here so this module can load before the adapter finishes initializing.
    from plugins.platforms.mattermost.adapter import _build_file_upload_form, _url_and_token

    try:
        import aiohttp
    except ImportError:
        return send_error("aiohttp not installed. Run: pip install aiohttp")
    base_url, token = _url_and_token(pconfig)
    base_url, token = base_url.rstrip("/"), token.strip()
    if not base_url or not token:
        return send_error("Mattermost standalone send: MATTERMOST_URL and MATTERMOST_TOKEN must both be set")
    upload_headers = {"Authorization": f"Bearer {token}"}
    headers = {**upload_headers, "Content-Type": "application/json"}
    proxy = resolve_proxy_url(platform_env_var="MATTERMOST_PROXY")
    try:  # one ClientSession (with proxy) covers the optional uploads + final post
        _sess_kw, _req_kw = proxy_kwargs_for_aiohttp(proxy)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60), **_sess_kw) as session:
            file_ids: list[str] = []
            for media in media_files or []:
                file_path = _standalone_media_path(media)
                if not file_path or not os.path.exists(file_path):
                    continue
                payload_bytes = await asyncio.to_thread(Path(file_path).read_bytes)
                form = _build_file_upload_form(
                    chat_id, payload_bytes, os.path.basename(file_path))
                async with session.post(f"{base_url}/api/v4/files", data=form, headers=upload_headers,
                                        **_req_kw) as upload_resp:
                    if upload_resp.status not in {200, 201}:
                        body = await upload_resp.text()
                        return send_error(f"Mattermost file upload failed ({upload_resp.status}): {body[:400]}")
                    upload_data = await upload_resp.json()
                    file_ids.extend(info["id"] for info in upload_data.get("file_infos", []) if info.get("id"))
            message = await _guard_hr_standalone(pconfig, chat_id, message, session, base_url, headers, _req_kw)
            payload: dict[str, Any] = {"channel_id": chat_id, "message": message}
            if thread_id:
                payload["root_id"] = thread_id
            if file_ids:
                payload["file_ids"] = file_ids
            async with session.post(f"{base_url}/api/v4/posts", headers=headers, json=payload, **_req_kw) as resp:
                if resp.status not in {200, 201}:
                    body = await resp.text()
                    return send_error(f"Mattermost API error ({resp.status}): {body[:400]}")
                data = await resp.json()
            return {"success": True, "platform": "mattermost", "chat_id": chat_id, "message_id": data.get("id")}
    except aiohttp.ClientError as exc:  # the text may echo the proxy URL: it reaches the model
        return send_error(f"Mattermost send failed (network): {describe_proxy_error(exc, proxy) or exc}")
    except Exception as exc:
        return send_error(f"Mattermost send failed: {describe_proxy_error(exc, proxy) or exc}")
