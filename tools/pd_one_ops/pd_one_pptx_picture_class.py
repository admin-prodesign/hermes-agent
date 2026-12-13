"""Per-picture pixel class + keep/convert disposition (no deck-wide fingerprint)."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Callable, Literal

from tools.pd_one_ops.pd_one_pptx_picture_read import (
    PICTURE_READ_JOB_CAP,
    PICTURE_READ_SLIDE_CAP,
    _first_json_object,
    append_usage_row,
    can_start_picture_reader,
    response_total_tokens,
    usage_total_tokens,
)

CLASS_SCHEMA = 'pd-one.pptx-picture-class.v1'

PixelClass = Literal[
    'photograph',
    'annotated_photograph',
    'screenshot',
    'table_chart_diagram',
    'designed_non_photo',
    'generated_graphic',
    'unclear',
]

Disposition = Literal['keep', 'convert']

_CLASSIFY_PROMPT = """You classify one embedded PPTX picture region. Reply with ONLY one JSON object.

Judge the pixels in the image, not whether the deck has selectable text elsewhere.

pixel_class must be exactly one of:
- photograph — real camera capture; uneven light, materials, perspective
- annotated_photograph — photograph with labels, numbers, seals, or marks that belong on the photo
- screenshot — real product UI capture (lists, buttons, aligned chrome)
- table_chart_diagram — designed table, chart, diagram, or KPI cards meant as structure
- designed_non_photo — intentional infographic/cards/slides-as-art without being a camera photo
- generated_graphic — glow, perfect geometry, blueprint style, watermark-style illustration
- unclear — cannot confidently class

Also set:
- critical_labels_present (bool) — conversion would drop a number, label, seal, or mark the picture exists to show
- values_unclear (bool) — any important printed value is unreadable

Required keys: schema, slide_index, picture_index, pixel_class, critical_labels_present, values_unclear
Optional: depicts (short phrase)

Forbidden: tools, commentary, invented values."""


def normalize_pixel_class(label: str) -> str:
    value = str(label or '').strip().lower().replace('-', '_')
    aliases = {
        'annotated_photo': 'annotated_photograph',
        'table': 'table_chart_diagram',
        'chart': 'table_chart_diagram',
        'diagram': 'table_chart_diagram',
        'designed': 'designed_non_photo',
        'generated-graphic': 'generated_graphic',
    }
    return aliases.get(value, value)


def decide_picture_disposition(
    pixel_class: str,
    *,
    critical_labels_present: bool = False,
    values_unclear: bool = False,
) -> Disposition:
    """Map a vision class label to keep or convert. Pure; safe for unit tests."""
    if values_unclear or critical_labels_present:
        return 'keep'
    normalized = normalize_pixel_class(pixel_class)
    if normalized in {'photograph', 'annotated_photograph', 'unclear'}:
        return 'keep'
    if normalized in {
        'screenshot',
        'table_chart_diagram',
        'designed_non_photo',
        'generated_graphic',
    }:
        return 'convert'
    raise ValueError(f'unsupported pixel_class for disposition: {pixel_class!r}')


_ALLOWED_CLASSES = frozenset(
    {
        'photograph',
        'annotated_photograph',
        'screenshot',
        'table_chart_diagram',
        'designed_non_photo',
        'generated_graphic',
        'unclear',
    }
)


def validate_class_payload(payload: dict[str, Any], *, slide_index: int, picture_index: int) -> bool:
    if payload.get('schema') != CLASS_SCHEMA:
        return False
    if int(payload.get('slide_index') or 0) != int(slide_index):
        return False
    if int(payload.get('picture_index') or 0) != int(picture_index):
        return False
    pixel_class = payload.get('pixel_class')
    if not isinstance(pixel_class, str):
        return False
    if normalize_pixel_class(pixel_class) not in _ALLOWED_CLASSES:
        return False
    try:
        decide_picture_disposition(
            pixel_class,
            critical_labels_present=bool(payload.get('critical_labels_present')),
            values_unclear=bool(payload.get('values_unclear')),
        )
    except ValueError:
        return False
    return True


def _png_data_url(png_bytes: bytes) -> str:
    encoded = base64.standard_b64encode(png_bytes).decode('ascii')
    return f'data:image/png;base64,{encoded}'


def classify_picture_once(
    *,
    slide_index: int,
    picture_index: int,
    png_bytes: bytes,
    call_fn: Callable[..., Any] | None = None,
) -> tuple[dict[str, Any] | None, int, str | None]:
    """One vision completion classifying a single picture. No parent transcript."""
    if call_fn is None:
        from agent.auxiliary_client import call_llm

        def _default_call(**kwargs: Any) -> Any:
            return call_llm(task='vision', messages=kwargs['messages'], max_tokens=1024, temperature=0)

        call_fn = _default_call

    prompt = (
        f'{_CLASSIFY_PROMPT}\n\nslide_index: {slide_index}\npicture_index: {picture_index}'
    )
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
    from agent.auxiliary_client import extract_content_or_reasoning

    text = extract_content_or_reasoning(response)
    payload = _first_json_object(text)
    if tokens > PICTURE_READ_SLIDE_CAP:
        if payload and validate_class_payload(payload, slide_index=slide_index, picture_index=picture_index):
            return payload, tokens, 'slide_cap_exceeded_kept_class'
        return None, tokens, 'slide_cap_exceeded'
    if not payload or not validate_class_payload(payload, slide_index=slide_index, picture_index=picture_index):
        return None, tokens, 'invalid_class_payload'
    return payload, tokens, None


def class_row_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    disposition = decide_picture_disposition(
        str(payload.get('pixel_class') or ''),
        critical_labels_present=bool(payload.get('critical_labels_present')),
        values_unclear=bool(payload.get('values_unclear')),
    )
    return {
        'schema': CLASS_SCHEMA,
        'slide_index': int(payload['slide_index']),
        'picture_index': int(payload['picture_index']),
        'pixel_class': normalize_pixel_class(str(payload['pixel_class'])),
        'critical_labels_present': bool(payload.get('critical_labels_present')),
        'values_unclear': bool(payload.get('values_unclear')),
        'depicts': payload.get('depicts') if isinstance(payload.get('depicts'), str) else None,
        'disposition': disposition,
    }


def run_classify_picture(
    *,
    slide_index: int,
    picture_index: int,
    png_bytes: bytes,
    usage_path: str | None = None,
    call_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    if slide_index < 1 or picture_index < 1:
        raise ValueError('slide_index and picture_index must be >= 1')
    if not png_bytes:
        raise ValueError('picture payload is empty')
    if not can_start_picture_reader():
        return {
            'status': 'blocked',
            'blocker': 'picture_reader_unavailable',
            'model_started': False,
            'picture_read_tokens': 0,
        }
    usage_file: Path | None = None
    if usage_path:
        usage_file = Path(usage_path)
        if usage_total_tokens(usage_file) >= PICTURE_READ_JOB_CAP:
            return {
                'status': 'blocked',
                'blocker': 'job_cap_reached',
                'model_started': False,
                'picture_read_tokens': 0,
            }
    before = usage_total_tokens(usage_file) if usage_file else 0
    payload, tokens, err = classify_picture_once(
        slide_index=slide_index,
        picture_index=picture_index,
        png_bytes=png_bytes,
        call_fn=call_fn,
    )
    if usage_file is not None:
        append_usage_row(
            usage_file,
            {
                'kind': 'picture_class',
                'slide_index': slide_index,
                'picture_index': picture_index,
                'total_tokens': tokens,
                'status': 'ok' if payload else 'failed',
                'error': err,
                'job_total_before': before,
                'job_total_after': before + tokens,
            },
        )
    if payload is None:
        return {
            'status': 'blocked',
            'blocker': err or 'picture_class_failed',
            'model_started': bool(tokens),
            'picture_read_tokens': tokens,
        }
    row = class_row_from_payload(payload)
    return {
        'status': 'ok',
        'model_started': bool(tokens),
        'picture_read_tokens': tokens,
        'classification': row,
        'warning': err,
    }


def sorted_picture_shapes(slide: Any) -> list[Any]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    pictures = [shape for shape in slide.shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE]
    pictures.sort(key=lambda shape: (int(shape.top), int(shape.left)))
    return pictures


def picture_png_bytes(shape: Any) -> bytes:
    blob = getattr(shape, 'image', None)
    if blob is None:
        return b''
    return bytes(blob.blob)


def _printed_banner_title(slide: Any) -> str:
    for shape in slide.shapes:
        if not getattr(shape, 'has_text_frame', False):
            continue
        text = (shape.text_frame.text or '').strip()
        if not text:
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith('【') and '】' in line:
                return line
    return ''


def graft_native_from_spec(
    slide: Any,
    picture_shape: Any,
    spec: dict[str, Any],
    *,
    merge_body: bool = False,
) -> dict[str, Any]:
    """Remove one picture and place editable title/body from a slide spec. No model."""
    from tools.pd_one_ops.pd_one_pptx_picture_read import validate_slide_spec
    from tools.pd_one_ops.pd_one_pptx_picture_build import (
        _append_body_lines,
        _fill_body,
        _fix_title_geometry,
    )
    from tools.pd_one_ops.pd_one_pptx_picture_build import _body_lines as spec_body_lines

    slide_index = int(spec.get('slide_index') or 1)
    if not validate_slide_spec(spec, slide_index=slide_index):
        raise ValueError('invalid slide spec for graft')
    spec_title = str(spec.get('title') or '').strip()
    printed = _printed_banner_title(slide)
    if slide.shapes.title is not None:
        if printed:
            slide.shapes.title.text = printed
        elif spec_title:
            slide.shapes.title.text = spec_title
        _fix_title_geometry(slide.shapes.title)
    lines = spec_body_lines(spec)
    if lines:
        if merge_body:
            _append_body_lines(slide, lines)
        else:
            _fill_body(slide, lines)
    element = picture_shape._element
    element.getparent().remove(element)
    title_used = printed or spec_title
    return {'grafted': True, 'title': title_used, 'line_count': len(lines)}


__all__ = [
    'CLASS_SCHEMA',
    'decide_picture_disposition',
    'normalize_pixel_class',
    'validate_class_payload',
    'classify_picture_once',
    'run_classify_picture',
    'sorted_picture_shapes',
    'picture_png_bytes',
    'graft_native_from_spec',
]