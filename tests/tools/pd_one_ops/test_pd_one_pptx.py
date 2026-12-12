"""Behaviour contracts for unified employee pd_one_pptx (no model, no network)."""

from __future__ import annotations

import hashlib
import re
import shutil
import zipfile
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.util import Inches

from tools.pd_one_ops import pd_one_pptx as unified
from tools.pd_one_ops import pd_one_pptx_company_convert as company
from tools.pd_one_ops import pd_one_pptx_ops as pptx_ops
from tools.pd_one_ops.pd_one_dangerous_command_audit import (
    _looks_like_pptx_company_convert,
    _looks_like_pptx_firm_generate,
)

REPO = Path(__file__).resolve().parents[3]
FIRM_TEMPLATE = REPO / "profiles/pdone/skills/pd-one/pd-one-firm-template/firm-template.pptx"


@pytest.fixture()
def pdone_roots(tmp_path, monkeypatch):
    profile = tmp_path / "pdone"
    (profile / "artifacts").mkdir(parents=True)
    (profile / "tmp").mkdir(parents=True)
    (profile / "cache/documents").mkdir(parents=True)
    (profile / "templates").mkdir(parents=True)
    if FIRM_TEMPLATE.is_file():
        shutil.copy2(FIRM_TEMPLATE, profile / "templates/firm-template.pptx")
    monkeypatch.setattr(pptx_ops, "ROOT", lambda: profile)
    monkeypatch.setattr(company, "INPUT_ROOTS", pptx_ops.INPUT_ROOTS)
    monkeypatch.setattr(company, "OUTPUT_ROOTS", pptx_ops.OUTPUT_ROOTS)
    monkeypatch.setattr(
        pptx_ops,
        "FIRM_TEMPLATE",
        lambda: profile / "templates/firm-template.pptx",
    )
    monkeypatch.setattr(
        company,
        "resolve_firm_template",
        lambda: profile / "templates/firm-template.pptx",
    )
    ok_sanitize = lambda *_a, **_k: {"status": "ok"}
    monkeypatch.setattr(pptx_ops, "_run_sanitize", ok_sanitize)
    monkeypatch.setattr(pptx_ops, "_run_no_corruption_gate", ok_sanitize)
    monkeypatch.setattr(company, "_run_sanitize", ok_sanitize)
    monkeypatch.setattr(company, "_run_no_corruption_gate", ok_sanitize)
    return profile


def _png(path: Path) -> str:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 24), (20, 100, 200)).save(path)
    return str(path)


def _write_picture_only(path: Path, png: Path) -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(_png(png), Inches(1), Inches(1), width=Inches(6))
    prs.save(str(path))
    with zipfile.ZipFile(path, "r") as zin:
        slide_xml = zin.read("ppt/slides/slide1.xml")
        rest = {name: zin.read(name) for name in zin.namelist() if name != "ppt/slides/slide1.xml"}
    xml = slide_xml.decode("utf-8").replace("<a:t>", "").replace("</a:t>", "")
    with zipfile.ZipFile(path, "w") as zout:
        for name, payload in rest.items():
            zout.writestr(name, payload)
        zout.writestr("ppt/slides/slide1.xml", xml.encode("utf-8"))


def _write_labeled_deck(path: Path, *, label: str) -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "Title"
    box = slide.shapes.add_textbox(Inches(0.8), Inches(1.5), Inches(8), Inches(4))
    box.text_frame.text = label
    prs.save(str(path))


def _package_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        return "\n".join(archive.read(name).decode("utf-8", "replace") for name in archive.namelist() if name.endswith(".xml"))


def test_list_includes_core_actions():
    result = unified.action_list()
    names = set(result["actions"])
    assert {"list", "convert", "classify_picture", "generate", "edit"} <= names
    assert result["model_started"] is False
    assert result["picture_read_tokens"] == 0


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_generate_two_slide_deck(pdone_roots):
    out = pdone_roots / "artifacts/gen_two.pptx"
    spec = {
        "title": "Dept report",
        "subtitle": "Q4 summary",
        "slides": [
            {"layout": "cover", "title": "Cover EN 封面", "body": []},
            {
                "layout": "content",
                "title": "Results",
                "body": ["Line one", "Line two"],
            },
        ],
    }
    result = unified.action_generate(spec=spec, output_path=out)
    assert result["status"] == "ok"
    assert result["model_started"] is False
    assert result["picture_read_tokens"] == 0
    blob = _package_text(out)
    assert unified.SAMPLE_SUBTITLE_STRINGS[0] not in blob
    assert unified.SAMPLE_SUBTITLE_STRINGS[1] not in blob
    assert "Pro-Design Group" in blob or "良器集團" in blob
    title_match = re.search(
        r'name="Title[^"]*".*?<a:ext cx="(\d+)" cy="(\d+)"',
        blob,
        flags=re.DOTALL,
    )
    assert title_match is not None
    assert int(title_match.group(1)) >= int(title_match.group(2))
    assert 'vert="' not in title_match.group(0)
    assert "sldNum" in blob or 'type="sldNum"' in blob


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_generate_refuses_empty_slide_title(pdone_roots):
    out = pdone_roots / "artifacts/gen_bad.pptx"
    spec = {
        "title": "Deck",
        "slides": [{"layout": "cover", "title": "", "body": []}],
    }
    with pytest.raises(ValueError, match="title"):
        unified.action_generate(spec=spec, output_path=out)


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_edit_refuses_non_unique_match_and_preserves_source(pdone_roots):
    source = pdone_roots / "artifacts/dup_label.pptx"
    _write_labeled_deck(source, label="DUPLICATE")
    slide2 = Presentation(str(source))
    slide2.slides.add_slide(slide2.slide_layouts[5])
    slide2.slides[1].shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1)).text_frame.text = "DUPLICATE"
    slide2.save(str(source))
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    out = pdone_roots / "artifacts/dup_label_out.pptx"
    result = unified.action_edit(
        input_path=source,
        replacements=[["DUPLICATE", "ONCE"]],
        output_path=out,
    )
    assert result["status"] == "blocked"
    assert not out.exists()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    assert result["safety"]["admin_only"] is False


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_convert_picture_only_delegates_to_company_path(pdone_roots, monkeypatch):
    from tools.pd_one_ops import pd_one_pptx_picture_read as picture_read

    source = pdone_roots / "artifacts/picture_only_unified.pptx"
    out = pdone_roots / "artifacts/picture_only_out.pptx"
    _write_picture_only(source, pdone_roots / "artifacts/pixel_unified.png")
    monkeypatch.setattr(picture_read, "can_start_picture_reader", lambda: False)
    result = unified.action_convert(
        source_path=source,
        output_path=out,
    )
    assert result["status"] == "blocked"
    assert result["blocker"] == "picture_reader_unavailable"
    assert result.get("delegated_from") == company.CAPABILITY
    assert result["picture_read_tokens"] == 0
    assert not out.exists()


def test_audit_redirects_python_pptx_generate_to_pd_one_pptx():
    command = """
from pptx import Presentation
from tools.pd_one_ops.pd_one_pptx_ops import load_firm_presentation, save_presentation
prs = load_firm_presentation()
slide = prs.slides.add_slide(prs.slide_layouts[0])
slide.shapes.title.text = "Weekly"
save_presentation(prs, "/profiles/pdone/artifacts/deck-out.pptx")
"""
    assert _looks_like_pptx_firm_generate(command)
    assert not _looks_like_pptx_company_convert(command)