"""页面范围解析与 PDF 抽页测试（Review Focus #2）。"""

from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from app.services.pdf_utils import (
    PageRangeError,
    extract_pages,
    page_count,
    parse_page_range,
    scale_pdf,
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


def test_scale_pdf_scales_page_dimensions(tmp_path: Path):
    """scale_pdf 按百分比缩放：页面宽高同比例变化（50% 减半、200% 加倍）。"""
    pdf_in = tmp_path / "src.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    with pdf_in.open("wb") as fh:
        writer.write(fh)

    out50 = scale_pdf(pdf_in, 50, tmp_path / "out50.pdf")
    box50 = PdfReader(str(out50)).pages[0].mediabox
    assert float(box50.width) == 100.0
    assert float(box50.height) == 50.0

    out200 = scale_pdf(pdf_in, 200, tmp_path / "out200.pdf")
    box200 = PdfReader(str(out200)).pages[0].mediabox
    assert float(box200.width) == 400.0
    assert float(box200.height) == 200.0
