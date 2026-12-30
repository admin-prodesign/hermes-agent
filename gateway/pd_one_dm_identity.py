"""One authorization identity for a Mattermost DM and a parity portal turn.

The session platform stays ``api_server`` on a portal turn, so routing and
delivery do not change. Gates that authorize a Mattermost DM read this module
instead of the raw platform. A parity turn without a resolved Mattermost id
is not an identity.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from gateway.session_context import get_session_env


@dataclass(frozen=True)
class DmAuthority:
    """The employee a DM-equivalent check authorizes."""

    user_id: str
    chat_type: str
    chat_id: str
    parity: bool


def current_dm_authority() -> Optional[DmAuthority]:
    """Return the DM authority for this turn, or ``None`` when none applies.

    A bound parity portal scope wins. Otherwise a Mattermost session uses its
    own bound sender. Other platforms return ``None``.
    """
    from gateway.portal_turn_scope import PortalScopeMissing, active_portal_scope

    try:
        scope = active_portal_scope()
    except PortalScopeMissing:
        return None
    if scope is not None and scope.parity:
        user_id = str(scope.mattermost_user_id or "").strip()
        if not user_id:
            return None
        return DmAuthority(
            user_id=user_id, chat_type="dm",
            chat_id=f"portal-dm:{user_id}", parity=True)
    platform = (get_session_env("HERMES_SESSION_PLATFORM", "") or "").strip().lower()
    if platform != "mattermost":
        return None
    user_id = (get_session_env("HERMES_SESSION_USER_ID", "") or "").strip()
    chat_type = (get_session_env("HERMES_SESSION_CHAT_TYPE", "") or "").strip().lower()
    chat_id = (get_session_env("HERMES_SESSION_CHAT_ID", "") or "").strip()
    if not user_id:
        return None
    return DmAuthority(user_id=user_id, chat_type=chat_type, chat_id=chat_id, parity=False)


def authority_is_mattermost_dm() -> bool:
    """True when this turn is authorized as a Mattermost DM."""
    authority = current_dm_authority()
    return authority is not None and authority.chat_type in {"dm", "direct"}


def skill_platform(default: str = "") -> str:
    """Skill disable lists follow Mattermost on a parity portal turn."""
    authority = current_dm_authority()
    if authority is not None and authority.parity:
        return "mattermost"
    return default
