"""页面范围解析与 PDF 抽页测试（Review Focus #2）。"""

from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from app.services.pdf_utils import (
    PageRangeError,
    extract_pages,
    fit_to_media,
    page_count,
    parse_page_range,
)


def _make_pdf(path: Path, pages: int) -> Path:
    """生成多页 PDF，第 i 页宽度为 72+10*i，用宽度区分页序。"""
    writer = PdfWriter()
    for i in range(pages):
        writer.add_blank_page(width=72 + 10 * i, height=72)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def test_parse_empty_returns_all():
    assert parse_page_range("", 5) == [1, 2, 3, 4, 5]


def test_parse_comma_and_range():
    assert parse_page_range("1-3,5", 10) == [1, 2, 3, 5]


def test_parse_single_page_and_dedupe_sorted():
    assert parse_page_range("5,3,3,4-5", 10) == [3, 4, 5]


def test_parse_open_ended_range():
    assert parse_page_range("4-", 6) == [4, 5, 6]


def test_parse_out_of_range_raises():
    with pytest.raises(PageRangeError):
        parse_page_range("1-99", 5)


def test_parse_reversed_range_raises():
    with pytest.raises(PageRangeError):
        parse_page_range("5-2", 10)


def test_parse_garbage_raises():
    with pytest.raises(PageRangeError):
        parse_page_range("abc", 5)


def test_parse_zero_page_raises():
    with pytest.raises(PageRangeError):
        parse_page_range("0", 5)


def test_page_range_error_is_valueerror():
    assert issubclass(PageRangeError, ValueError)


def test_page_count(tmp_path: Path):
    pdf = _make_pdf(tmp_path / "five.pdf", 5)
    assert page_count(pdf) == 5


def test_extract_pages_produces_subset(tmp_path: Path):
    pdf_in = _make_pdf(tmp_path / "five.pdf", 5)
    pdf_out = tmp_path / "out.pdf"
    result = extract_pages(pdf_in, [1, 3], pdf_out)
    assert result == pdf_out
    reader = PdfReader(str(pdf_out))
    widths = [float(p.mediabox.width) for p in reader.pages]
    assert widths == [72.0, 92.0]  # 顺序：第 1 页在前、第 3 页在后


def test_extract_full_is_copy(tmp_path: Path):
    pdf_in = _make_pdf(tmp_path / "five.pdf", 5)
    pdf_out = tmp_path / "full.pdf"
    extract_pages(pdf_in, [1, 2, 3, 4, 5], pdf_out)
    reader = PdfReader(str(pdf_out))
    assert [float(p.mediabox.width) for p in reader.pages] == [72.0, 82.0, 92.0, 102.0, 112.0]
    assert pdf_out.read_bytes() == pdf_in.read_bytes()  # 钉住 copyfile 直通：字节完全一致
    assert pdf_out.stat().st_size > 0


def test_extract_pages_rejects_out_of_range(tmp_path: Path):
    pdf_in = _make_pdf(tmp_path / "five.pdf", 5)
    with pytest.raises(PageRangeError, match="超出范围"):
        extract_pages(pdf_in, [0], tmp_path / "zero.pdf")
    with pytest.raises(PageRangeError, match="超出范围"):
        extract_pages(pdf_in, [6], tmp_path / "six.pdf")


def test_parse_open_ended_beyond_total_is_out_of_range():
    with pytest.raises(PageRangeError, match="越界"):
        parse_page_range("10-", 5)


def test_parse_reversed_still_reports_reversed():
    with pytest.raises(PageRangeError, match="反序"):
        parse_page_range("5-2", 10)


def _make_page_pdf(path: Path, width: float, height: float) -> Path:
    """生成单页 PDF，页面内注入一条路径内容（用于断言内容流被变换）。"""
    from pypdf.generic import DecodedStreamObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=width, height=height)
    stream = DecodedStreamObject()
    stream.set_data(b"0 0 m 100 0 l 100 100 l S")
    page.replace_contents(stream)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _cm_scale(path: Path) -> float:
    """读出页面内容流里 cm 变换的缩放因子（无 cm 时报错）。"""
    import re

    data = PdfReader(str(path)).pages[0].get_contents().get_data()
    m = re.search(rb"([-\d.]+) [-\d.]+ [-\d.]+ [-\d.]+ [-\d.]+ [-\d.]+ cm", data)
    assert m is not None, "内容流缺少 cm 变换矩阵"
    return float(m.group(1))


def test_fit_to_media_snaps_page_to_media(tmp_path: Path):
    """页面尺寸 ≠ media → 归一到 media 精确尺寸（真机对不匹配作业置 stopped）。"""
    pdf_in = _make_page_pdf(tmp_path / "src.pdf", 200, 100)

    out = fit_to_media(pdf_in, "iso_a4_210x297mm", 100, tmp_path / "fit.pdf")

    box = PdfReader(str(out)).pages[0].mediabox
    assert float(box.width) == 595.28
    assert float(box.height) == 841.89
    # 原文件不被覆盖
    orig = PdfReader(str(pdf_in)).pages[0].mediabox
    assert float(orig.width) == 200.0
    assert float(orig.height) == 100.0


def test_fit_to_media_noop_when_page_matches_media(tmp_path: Path):
    """页面已是精确 media 尺寸且无缩放 → 返回原文件，不产生新文件。"""
    pdf_in = _make_page_pdf(tmp_path / "src.pdf", 595.28, 841.89)

    out = fit_to_media(pdf_in, "iso_a4_210x297mm", 100, tmp_path / "fit.pdf")

    assert out == pdf_in
    assert not (tmp_path / "fit.pdf").exists()


def test_fit_to_media_shrinks_oversize_page(tmp_path: Path):
    """A3 页面提交 A4 → 内容等比缩小（contain）适配，框为 A4。"""
    pdf_in = _make_page_pdf(tmp_path / "src.pdf", 841.89, 1190.55)

    out = fit_to_media(pdf_in, "iso_a4_210x297mm", 100, tmp_path / "fit.pdf")

    box = PdfReader(str(out)).pages[0].mediabox
    assert float(box.width) == 595.28
    assert float(box.height) == 841.89
    assert _cm_scale(out) == pytest.approx(0.707, abs=0.001)


def test_fit_to_media_applies_scale_percent_without_leaking_box(tmp_path: Path):
    """缩放 150%：内容放大 1.5 倍，页面框仍是 media 精确尺寸（不外泄）。"""
    pdf_in = _make_page_pdf(tmp_path / "src.pdf", 595.28, 841.89)

    out = fit_to_media(pdf_in, "iso_a4_210x297mm", 150, tmp_path / "fit.pdf")

    box = PdfReader(str(out)).pages[0].mediabox
    assert float(box.width) == 595.28
    assert float(box.height) == 841.89
    assert _cm_scale(out) == pytest.approx(1.5, abs=0.001)


def test_fit_to_media_rejects_unknown_media(tmp_path: Path):
    """无法解析的 media 名 → ValueError 中文报错。"""
    pdf_in = _make_page_pdf(tmp_path / "src.pdf", 200, 100)
    with pytest.raises(ValueError, match="无法解析"):
        fit_to_media(pdf_in, "letter", 100, tmp_path / "fit.pdf")
