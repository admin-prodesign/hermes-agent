"""Bounded one-shot vision reads for picture-only PPTX slides (no tools, no parent transcript)."""

from __future__ import annotations

import base64
import json
import logging
import re
import zipfile
from pathlib import Path
from typing import Any, Callable

PICTURE_READ_JOB_CAP = 200_000
PICTURE_READ_SLIDE_CAP = 40_000
USAGE_SCHEMA = 'pd-one.pptx-picture-read-usage.v1'
_SPEC_SCHEMA = 'pd-one.pptx-slide-spec.v1'

_READ_LOGGER = logging.getLogger('pd_one_ops')

_SLIDE_PROMPT = """You are a slide OCR reader for company PPTX rebuild. Reply with ONLY one JSON object, no markdown.

Copy printed text exactly. Do not invent numbers, names, dates, or claims. Unclear text stays [?]. Unlabeled chart points stay 未標示.

Required keys:
- schema: "pd-one.pptx-slide-spec.v1"
- slide_index: (integer given)
- depicts: one short phrase for what the slide picture does
- layout: firm Light layout name (e.g. "封面 Title", "內文 Content") or "native-table"
- title: slide title string (may be empty)
- lines: array of body strings in reading order

Optional: text (single block), relations, design, regions (array).

Forbidden: tools, extra commentary, invented facts."""


def can_start_picture_reader() -> bool:
    try:
        from agent.auxiliary_client import aux_probe_mode, resolve_vision_provider_client

        with aux_probe_mode():
            return any(
                resolve_vision_provider_client(**kw)[1] is not None for kw in ({}, {'provider': 'auto'})
            )
    except Exception:
        _READ_LOGGER.exception('picture reader availability probe failed')
        return False


def should_start_next_slide_read(usage_path: Path | None, *, job_cap: int = PICTURE_READ_JOB_CAP) -> bool:
    return usage_total_tokens(usage_path) < job_cap


def usage_total_tokens(usage_path: Path | None) -> int:
    if usage_path is None or not usage_path.is_file():
        return 0
    total = 0
    for line in usage_path.read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        total += int(row.get('total_tokens') or 0)
    return total


def append_usage_row(usage_path: Path, row: dict[str, Any]) -> None:
    usage_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {'schema': USAGE_SCHEMA, **row}
    with usage_path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + '\n')


def response_total_tokens(response: Any) -> int:
    usage = getattr(response, 'usage', None)
    if usage is None:
        return 0
    total = getattr(usage, 'total_tokens', None)
    if total is not None:
        return int(total)
    prompt = int(getattr(usage, 'prompt_tokens', 0) or 0)
    completion = int(getattr(usage, 'completion_tokens', 0) or 0)
    return prompt + completion


def _png_data_url(png_bytes: bytes) -> str:
    encoded = base64.standard_b64encode(png_bytes).decode('ascii')
    return f'data:image/png;base64,{encoded}'


def _first_json_object(text: str) -> dict[str, Any] | None:
    text = (text or '').strip()
    if not text:
        return None
    fenced = re.search(r'```(?:json)?\s*(\{.*\})\s*```', text, flags=re.DOTALL)
    if fenced:
        text = fenced.group(1)
    start = text.find('{')
    end = text.rfind('}')
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def validate_slide_spec(spec: dict[str, Any], *, slide_index: int) -> bool:
    if spec.get('schema') != _SPEC_SCHEMA:
        return False
    if int(spec.get('slide_index') or 0) != int(slide_index):
        return False
    if not isinstance(spec.get('depicts'), str):
        return False
    if not isinstance(spec.get('layout'), str) or not str(spec.get('layout')).strip():
        return False
    title = spec.get('title')
    lines = spec.get('lines')
    if title is not None and not isinstance(title, str):
        return False
    if lines is not None and not isinstance(lines, list):
        return False
    return True


def _embed_png_map(source: Path) -> dict[int, bytes]:
    images: dict[int, bytes] = {}
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        slide_count = sum(1 for name in names if re.fullmatch(r'ppt/slides/slide\d+\.xml', name))
        for index in range(1, slide_count + 1):
            slide_name = f'ppt/slides/slide{index}.xml'
            rel_name = f'ppt/slides/_rels/slide{index}.xml.rels'
            if slide_name not in names or rel_name not in names:
                continue
            rels_xml = archive.read(rel_name).decode('utf-8', 'replace')
            slide_xml = archive.read(slide_name).decode('utf-8', 'replace')
            if len(re.findall(r'<p:pic\b', slide_xml)) != 1:
                continue
            embed_ids = re.findall(r'r:embed="([^"]+)"', slide_xml)
            if not embed_ids:
                continue
            rid = embed_ids[0]
            target_match = re.search(
                rf'<Relationship[^>]*Id="{re.escape(rid)}"[^>]*Target="([^"]+)"',
                rels_xml,
            )
            if not target_match:
                continue
            target = target_match.group(1)
            media_path = (Path('ppt/slides') / Path(target)).as_posix()
            media_path = re.sub(r'^ppt/slides/\.\./', 'ppt/', media_path)
            if media_path not in names:
                continue
            images[index] = archive.read(media_path)
    return images


def read_slide_spec_once(
    *,
    slide_index: int,
    png_bytes: bytes,
    call_fn: Callable[..., Any] | None = None,
) -> tuple[dict[str, Any] | None, int, str | None]:
    """One vision completion for a single slide PNG. Returns (spec, total_tokens, error)."""
    if call_fn is None:
        from agent.auxiliary_client import call_llm, extract_content_or_reasoning

        def _default_call(**kwargs: Any) -> Any:
            return call_llm(task='vision', messages=kwargs['messages'], max_tokens=4096, temperature=0)

        call_fn = _default_call

    prompt = f'{_SLIDE_PROMPT}\n\nslide_index: {slide_index}'
    messages = [
        {
            'role': 'user',
            'content': [
                {'type': 'text', 'text': prompt},
                {'type': 'image_url', 'image_url': {'url': _png_data_url(png_bytes)}},
            ],
        }
    ]
    try:
        response = call_fn(messages=messages)
    except Exception as exc:
        return None, 0, f'vision_call_failed:{type(exc).__name__}'
    tokens = response_total_tokens(response)
    if tokens > PICTURE_READ_SLIDE_CAP:
        from agent.auxiliary_client import extract_content_or_reasoning

        text = extract_content_or_reasoning(response)
        spec = _first_json_object(text)
        if spec and validate_slide_spec(spec, slide_index=slide_index):
            return spec, tokens, 'slide_cap_exceeded_kept_spec'
        return None, tokens, 'slide_cap_exceeded'
    from agent.auxiliary_client import extract_content_or_reasoning

    text = extract_content_or_reasoning(response)
    spec = _first_json_object(text)
    if not spec or not validate_slide_spec(spec, slide_index=slide_index):
        return None, tokens, 'invalid_spec'
    return spec, tokens, None


def read_picture_deck_specs(
    source: Path,
    *,
    usage_path: Path,
    specs_dir: Path,
    call_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Read each slide once; write usage rows before the next call. Stops at job cap."""
    png_map = _embed_png_map(source)
    if not png_map:
        return {
            'status': 'blocked',
            'blocker': 'no_slide_png',
            'picture_read_tokens': 0,
            'specs': [],
        }
    specs: list[dict[str, Any]] = []
    total_tokens = 0
    stopped_reason: str | None = None
    specs_dir.mkdir(parents=True, exist_ok=True)
    for slide_index in sorted(png_map):
        used = usage_total_tokens(usage_path)
        if used >= PICTURE_READ_JOB_CAP:
            stopped_reason = 'job_cap_reached'
            break
        spec, slide_tokens, err = read_slide_spec_once(
            slide_index=slide_index,
            png_bytes=png_map[slide_index],
            call_fn=call_fn,
        )
        row = {
            'slide_index': slide_index,
            'total_tokens': slide_tokens,
            'status': 'ok' if spec else 'failed',
            'error': err,
            'job_total_before': used,
            'job_total_after': used + slide_tokens,
        }
        append_usage_row(usage_path, row)
        total_tokens += slide_tokens
        if spec:
            spec_path = specs_dir / f'slide_{slide_index:02d}_spec.json'
            spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            specs.append(spec)
        if err == 'slide_cap_exceeded' or (spec is None and err not in {'slide_cap_exceeded_kept_spec'}):
            stopped_reason = stopped_reason or err or 'read_failed'
            if err != 'slide_cap_exceeded_kept_spec':
                break
        if used + slide_tokens >= PICTURE_READ_JOB_CAP:
            stopped_reason = 'job_cap_reached'
            break
    return {
        'status': 'ok' if specs and len(specs) == len(png_map) else 'partial',
        'picture_read_tokens': total_tokens,
        'spec_count': len(specs),
        'slide_count': len(png_map),
        'stopped_reason': stopped_reason,
        'specs': specs,
        'usage_path': str(usage_path),
        'specs_dir': str(specs_dir),
    }