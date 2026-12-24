"""Strip leaked internals from user-facing Mattermost outbound text.

Fenced and inline code stay intact so documented tags and samples survive.
"""

from __future__ import annotations

import re

_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_THINK_TAGS = (
    "think", "thinking", "reasoning", "thought", "REASONING_SCRATCHPAD",
    "思考", "反思", "推理", "推敲",
)
_THINK_BLOCK_RE = re.compile(
    rf"<({'|'.join(_THINK_TAGS)})\b[^>]*>.*?</\1>",
    re.DOTALL | re.IGNORECASE,
)
_THINK_UNTERMINATED_RE = re.compile(
    rf"(?:^|\n)[ \t]*<(?:{'|'.join(_THINK_TAGS)})\b[^>]*>.*\Z",
    re.DOTALL | re.IGNORECASE,
)
_OOB_BLOCK_RE = re.compile(
    r"\[OUT-OF-BAND USER MESSAGE\b[^\]]*\][\s\S]*?\[/OUT-OF-BAND USER MESSAGE\]",
    re.IGNORECASE,
)
_OOB_LINE_RE = re.compile(r"^\[/?OUT-OF-BAND USER MESSAGE\b[^\]]*\]\s*$", re.IGNORECASE | re.MULTILINE)
_STEER_LINE_RE = re.compile(
    r"^.*\bSteered into current run\b.*$",
    re.IGNORECASE | re.MULTILINE,
)
_SKILL_WRITE_LINE_RE = re.compile(
    r"^Skill '[^']+' (?:created|updated|deleted|patched).*$",
    re.IGNORECASE | re.MULTILINE,
)
_MEMORY_WRITE_LINE_RE = re.compile(
    r"^(?:Memory (?:saved|updated|written|entry added)|Saved to memory)\b.*$",
    re.IGNORECASE | re.MULTILINE,
)
_VERIFIER_FOOTER_RE = re.compile(
    r"^\s*⚠️?\s*File-mutation verifier:.*(?:\n[ \t]+•.*)*",
    re.MULTILINE,
)
_TOOL_FAILURE_LINE_RE = re.compile(
    r"^(?:Tool \S+ (?:returned error|failed)|Error executing tool\b).*$",
    re.IGNORECASE | re.MULTILINE,
)
_INTERNAL_PREFIX_RE = re.compile(
    r"^(?:\[internal\]|Runtime note:|\[System:).*$",
    re.IGNORECASE | re.MULTILINE,
)
_MULTI_BLANK_RE = re.compile(r"\n{3,}")


def _protect(text: str) -> tuple[str, list[str]]:
    held: list[str] = []

    def _hold(match: re.Match[str]) -> str:
        held.append(match.group(0))
        return f"\x00MMHOLD{len(held) - 1}\x00"

    protected = _FENCE_RE.sub(_hold, text)
    protected = _INLINE_CODE_RE.sub(_hold, protected)
    return protected, held


def _restore(text: str, held: list[str]) -> str:
    for index, chunk in enumerate(held):
        text = text.replace(f"\x00MMHOLD{index}\x00", chunk)
    return text


def sanitize_mattermost_outbound(text: str) -> str:
    """Return *text* with leaked internals removed and user-facing prose kept."""
    if not text:
        return text
    protected, held = _protect(str(text))
    cleaned = _THINK_BLOCK_RE.sub("", protected)
    cleaned = _THINK_UNTERMINATED_RE.sub("", cleaned)
    cleaned = _OOB_BLOCK_RE.sub("", cleaned)
    cleaned = _OOB_LINE_RE.sub("", cleaned)
    cleaned = _STEER_LINE_RE.sub("", cleaned)
    cleaned = _SKILL_WRITE_LINE_RE.sub("", cleaned)
    cleaned = _MEMORY_WRITE_LINE_RE.sub("", cleaned)
    cleaned = _VERIFIER_FOOTER_RE.sub("", cleaned)
    cleaned = _TOOL_FAILURE_LINE_RE.sub("", cleaned)
    cleaned = _INTERNAL_PREFIX_RE.sub("", cleaned)
    cleaned = _MULTI_BLANK_RE.sub("\n\n", cleaned).strip()
    return _restore(cleaned, held)
