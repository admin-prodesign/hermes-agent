"""HTTP route table for the api_server adapter."""

from __future__ import annotations

from typing import Any


def http_route_table(adapter: Any) -> list[tuple]:
    """(method, path, handler) rows registered by ``connect()``."""
    from gateway.platforms import api_server_artifacts as _portal_artifacts
    from gateway.platforms import api_server_room_grants as _room_grants
    from gateway.platforms import api_server_runs as _api_runs
    from gateway.platforms.api_server import _CRON_AVAILABLE

    routes: list[tuple] = [
        ("GET", "/health", adapter._handle_health),
        ("GET", "/health/detailed", adapter._handle_health_detailed),
        ("GET", "/v1/health", adapter._handle_health),
        ("GET", "/v1/models", adapter._handle_models),
        ("GET", "/api/model/options", adapter._handle_model_options),
        ("GET", "/v1/capabilities", adapter._handle_capabilities),
        ("GET", "/v1/skills", adapter._handle_skills),
        ("GET", "/v1/toolsets", adapter._handle_toolsets),
        ("GET", "/api/sessions", adapter._handle_list_sessions),
        ("POST", "/api/sessions", adapter._handle_create_session),
        ("GET", "/api/sessions/{session_id}", adapter._handle_get_session),
        ("PATCH", "/api/sessions/{session_id}", adapter._handle_patch_session),
        ("DELETE", "/api/sessions/{session_id}", adapter._handle_delete_session),
        ("GET", "/api/sessions/{session_id}/messages", adapter._handle_session_messages),
        ("GET", "/api/sessions/{session_id}/messages/{message_id}", adapter._handle_session_message),
        ("POST", "/api/sessions/{session_id}/fork", adapter._handle_fork_session),
        ("POST", "/api/sessions/{session_id}/chat", adapter._handle_session_chat),
        ("POST", "/api/sessions/{session_id}/chat/stream", adapter._handle_session_chat_stream),
        ("POST", "/api/sessions/{session_id}/model", adapter._handle_session_model_lock),
        ("POST", "/v1/chat/completions", adapter._handle_chat_completions),
        ("POST", "/v1/responses", adapter._handle_responses),
        ("GET", "/v1/responses/{response_id}", adapter._handle_get_response),
        ("DELETE", "/v1/responses/{response_id}", adapter._handle_delete_response),
        # Platform event ingress: authenticated by the target adapter's own verifier,
        # NOT API_SERVER_KEY (external platforms hold no API server key).
        ("POST", "/api/platforms/{platform}/events", adapter._handle_platform_event_callback),
        ("GET", "/api/jobs", adapter._handle_list_jobs),
        ("POST", "/api/jobs", adapter._handle_create_job),
        ("GET", "/api/jobs/{job_id}", adapter._handle_get_job),
        ("PATCH", "/api/jobs/{job_id}", adapter._handle_update_job),
        ("DELETE", "/api/jobs/{job_id}", adapter._handle_delete_job),
        ("POST", "/api/jobs/{job_id}/pause", adapter._handle_pause_job),
        ("POST", "/api/jobs/{job_id}/resume", adapter._handle_resume_job),
        ("POST", "/api/jobs/{job_id}/run", adapter._handle_run_job)]
    routes.extend(_room_grants._http_routes(adapter))
    routes.extend(_api_runs._http_routes(adapter))
    routes.extend(_portal_artifacts.http_routes(adapter))
    if _CRON_AVAILABLE:
        # Chronos fire webhook (NAS -> agent): authenticated by a NAS-minted JWT.
        routes.append(("POST", "/api/cron/fire", adapter._handle_cron_fire))
    return routes
