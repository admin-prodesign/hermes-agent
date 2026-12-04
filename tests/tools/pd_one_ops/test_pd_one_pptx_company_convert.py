"""Behaviour contracts for pd_one_pptx_company_convert (no model, no gateway)."""

from __future__ import annotations

import hashlib
import re
import shutil
import zipfile
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches, Pt
from lxml import etree
from pptx.oxml.ns import qn

from tools.pd_one_ops import pd_one_pptx_company_convert as company
from tools.pd_one_ops import pd_one_pptx_ops as pptx_ops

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
        rest = {
            name: zin.read(name)
            for name in zin.namelist()
            if name != "ppt/slides/slide1.xml"
        }
    xml = slide_xml.decode("utf-8").replace("<a:t>", "").replace("</a:t>", "")
    with zipfile.ZipFile(path, "w") as zout:
        for name, payload in rest.items():
            zout.writestr(name, payload)
        zout.writestr("ppt/slides/slide1.xml", xml.encode("utf-8"))


def _write_text_deck(path: Path, *, title: str, body: str, worker_note: str = "") -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = title
    box = slide.shapes.add_textbox(Inches(0.8), Inches(1.5), Inches(8), Inches(4))
    box.text_frame.text = body + ("\n" + worker_note if worker_note else "")
    prs.save(str(path))


def _inject_title_vert(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as zin:
        slide_xml = zin.read("ppt/slides/slide1.xml")
        rest = {
            name: zin.read(name)
            for name in zin.namelist()
            if name != "ppt/slides/slide1.xml"
        }
    root = etree.fromstring(slide_xml)
    for body in root.iter(qn("a:bodyPr")):
        body.set("vert", "eaVert")
    patched = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    with zipfile.ZipFile(path, "w") as zout:
        for name, payload in rest.items():
            zout.writestr(name, payload)
        zout.writestr("ppt/slides/slide1.xml", patched)


def _slide_xml_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        return archive.read("ppt/slides/slide1.xml").decode("utf-8")


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_picture_only_convert_is_refused_without_model(pdone_roots):
    source = pdone_roots / "artifacts/picture_only.pptx"
    _write_picture_only(source, pdone_roots / "artifacts/pixel.png")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    result = company.convert_company(
        source_path=source,
        output_path=pdone_roots / "artifacts/out_picture_only.pptx",
    )
    assert result["status"] == "blocked"
    assert result["blocker"] == "picture_deck_needs_spec"
    assert result["model_started"] is False
    assert result["picture_read_tokens"] == 0
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_vertical_title_is_horizontal_after_convert(pdone_roots):
    source = pdone_roots / "artifacts/vert_title.pptx"
    out = pdone_roots / "artifacts/vert_title_out.pptx"
    _write_text_deck(source, title="工程驗證：高溫儲存風險對比", body="內文說明")
    _inject_title_vert(source)
    result = company.convert_company(source_path=source, output_path=out, overwrite=True)
    assert result["status"] == "ok"
    slide_xml = _slide_xml_text(out)
    title_match = re.search(
        r'name="Title[^"]*".*?<a:ext cx="(\d+)" cy="(\d+)"',
        slide_xml,
        flags=re.DOTALL,
    )
    assert title_match is not None
    assert int(title_match.group(1)) > 0
    assert int(title_match.group(2)) > 0
    title_block = title_match.group(0)
    assert 'vert="' not in title_block


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_worker_note_removed_after_convert(pdone_roots):
    source = pdone_roots / "artifacts/worker_note.pptx"
    out = pdone_roots / "artifacts/worker_note_out.pptx"
    _write_text_deck(
        source,
        title="指標",
        body="資料說明",
        worker_note="Unclear axis label",
    )
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    blob = _slide_xml_text(out)
    assert "Unclear axis label" not in blob


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_source_sha256_unchanged_after_convert(pdone_roots):
    source = pdone_roots / "artifacts/source_hash.pptx"
    out = pdone_roots / "artifacts/source_hash_out.pptx"
    _write_text_deck(source, title="標題", body="正文")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    result = company.convert_company(source_path=source, output_path=out, overwrite=True)
    after = hashlib.sha256(source.read_bytes()).hexdigest()
    assert result["source"]["sha256_before"] == before
    assert result["source"]["sha256_after"] == after
    assert before == after


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_two_chart_fixture_keeps_both_series(pdone_roots):
    source = pdone_roots / "artifacts/two_charts.pptx"
    out = pdone_roots / "artifacts/two_charts_out.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "雙圖"
    for idx, (name, x) in enumerate([("系列甲", 0.5), ("系列乙", 4.5)]):
        data = CategoryChartData()
        data.categories = ["A", "B"]
        data.add_series(name, (idx + 1, idx + 2))
        slide.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED,
            Inches(x),
            Inches(1.4),
            Inches(3.2),
            Inches(3),
            data,
        )
    prs.save(str(source))
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    blob = company._package_text(out)
    assert "系列甲" in blob
    assert "系列乙" in blob


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_long_text_not_clipped_below_page(pdone_roots):
    source = pdone_roots / "artifacts/long_text.pptx"
    out = pdone_roots / "artifacts/long_text_out.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "長文"
    body = slide.shapes.add_textbox(Inches(0.7), Inches(1.2), Inches(8), Inches(5))
    body.text_frame.word_wrap = True
    run = body.text_frame.paragraphs[0].add_run()
    run.text = "字" * 520
    run.font.size = Pt(14)
    prs.save(str(source))
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    min_pt = company._min_body_pt(out)
    bottom = company._shape_bottom_max(out)
    prs_out = Presentation(str(out))
    assert min_pt >= company.MIN_BODY_PT
    assert bottom <= int(prs_out.slide_height) + 50000