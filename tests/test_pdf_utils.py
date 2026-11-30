"""页面范围解析与 PDF 抽页测试（Review Focus #2）。"""

import math
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, DecodedStreamObject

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
    """生成单页 PDF，注入非对称、偏离页面中心的路径内容。"""
    writer = PdfWriter()
    page = writer.add_blank_page(width=width, height=height)
    stream = DecodedStreamObject()
    stream.set_data(b"17 11 m 163 29 l 41 83 l S")
    page.replace_contents(stream)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _cm_matrices(page) -> list[tuple[float, ...]]:
    """按内容流顺序读出所有 cm 矩阵。"""
    contents = page.get_contents()
    assert contents is not None, "内容流缺少 cm 变换矩阵"
    stream = ContentStream(contents, page.pdf)
    return [
        tuple(float(value) for value in operands)
        for operands, operator in stream.operations
        if operator == b"cm"
    ]


def _multiply_ctm(left: tuple[float, ...], right: tuple[float, ...]) -> tuple[float, ...]:
    """按 PDF 内容流顺序组合两个 CTM。"""
    a, b, c, d, e, f = left
    g, h, i, j, k, l = right
    return (
        a * g + c * h,
        b * g + d * h,
        a * i + c * j,
        b * i + d * j,
        a * k + c * l + e,
        b * k + d * l + f,
    )


def _page_ctm(page) -> tuple[float, ...]:
    """组合页面全部内容流 cm，包含已折入的原 /Rotate。"""
    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for matrix in _cm_matrices(page):
        ctm = _multiply_ctm(ctm, matrix)
    return ctm


def _apply_ctm(ctm: tuple[float, ...], point: tuple[float, float]) -> tuple[float, float]:
    """把 CTM 应用于 PDF 用户空间坐标。"""
    a, b, c, d, e, f = ctm
    x, y = point
    return a * x + c * y + e, b * x + d * y + f


def _cm_scale(path: Path) -> float:
    """读出组合后内容 CTM 的等比缩放因子。"""
    a, b, *_ = _page_ctm(PdfReader(str(path)).pages[0])
    return math.hypot(a, b)


def _assert_fixed_a4(page):
    """断言页面不依赖 /Rotate，MediaBox/CropBox 均为竖向 A4。"""
    assert page.rotation == 0
    for box in (page.mediabox, page.cropbox):
        assert [float(value) for value in box] == pytest.approx(
            [0.0, 0.0, 595.28, 841.89], abs=0.001
        )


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

    page = PdfReader(str(out)).pages[0]
    _assert_fixed_a4(page)
    ctm = _page_ctm(page)
    assert ctm[:4] == pytest.approx([1.5, 0.0, 0.0, 1.5], abs=0.001)
    assert _cm_scale(out) == pytest.approx(1.5, abs=0.001)


def test_fit_to_media_rejects_unknown_media(tmp_path: Path):
    """无法解析的 media 名 → ValueError 中文报错。"""
    pdf_in = _make_page_pdf(tmp_path / "src.pdf", 200, 100)
    with pytest.raises(ValueError, match="无法解析"):
        fit_to_media(pdf_in, "letter", 100, tmp_path / "fit.pdf")


# —— 逐页内容旋转：固定纸张内用 CTM 表示旋转 ——


def _make_rot_pdf(path: Path, specs: list[tuple[float, float, int]]) -> Path:
    """按 [(宽, 高, /Rotate)] 生成带非对称离中心路径的多页 PDF。"""
    writer = PdfWriter()
    for width, height, rotate in specs:
        page = writer.add_blank_page(width=width, height=height)
        page.rotation = rotate
        stream = DecodedStreamObject()
        stream.set_data(b"17 11 m 163 29 l 41 83 l S")
        page.replace_contents(stream)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _has_quarter_turn_ctm(page) -> bool:
    """内容流是否含 90/270° 旋转矩阵（不含页面 /Rotate）。"""
    return any(abs(matrix[1]) > 0.1 and abs(matrix[2]) > 0.1 for matrix in _cm_matrices(page))


def test_fit_to_media_partial_page_rotation(tmp_path: Path):
    """稀疏映射只旋转指定页内容，所有页保持固定竖向 A4 且 /Rotate=0。"""
    pdf_in = _make_rot_pdf(tmp_path / "src.pdf", [(200, 100, 0)] * 3)

    out = fit_to_media(pdf_in, "iso_a4_210x297mm", 100, tmp_path / "fit.pdf", page_rotations={2: 90})

    reader = PdfReader(str(out))
    for page in reader.pages:
        _assert_fixed_a4(page)
    assert [_has_quarter_turn_ctm(page) for page in reader.pages] == [False, True, False]


def test_fit_to_media_rotation_adds_to_existing_rotate(tmp_path: Path):
    """原 90/270° 先折入内容，再叠加用户 90°，几何分别为 180/360°。"""
    pdf_in = _make_rot_pdf(tmp_path / "src.pdf", [(200, 100, 90), (200, 100, 270)])

    out = fit_to_media(pdf_in, "iso_a4_210x297mm", 100, tmp_path / "fit.pdf", page_rotations={1: 90, 2: 90})

    reader = PdfReader(str(out))
    points = [(17.0, 11.0), (163.0, 29.0), (200.0, 100.0)]
    expected_by_page = [
        [(397.64 - x, 470.945 - y) for x, y in points],
        [(197.64 + x, 370.945 + y) for x, y in points],
    ]
    for page, expected_points in zip(reader.pages, expected_by_page):
        _assert_fixed_a4(page)
        ctm = _page_ctm(page)
        for point, expected in zip(points, expected_points):
            assert _apply_ctm(ctm, point) == pytest.approx(expected, abs=0.001)


def test_fit_to_media_empty_rotations_preserves_noop_and_normalizes_rewritten_pages(tmp_path: Path):
    """空映射保留直通；一旦因尺寸重写，原 /Rotate 折入内容并清零。"""
    writer = PdfWriter()
    page = writer.add_blank_page(width=595.28, height=841.89)
    page.rotation = 90
    pdf_in = tmp_path / "src.pdf"
    with pdf_in.open("wb") as fh:
        writer.write(fh)

    out = fit_to_media(pdf_in, "iso_a4_210x297mm", 100, tmp_path / "fit.pdf", page_rotations={})
    assert out == pdf_in
    assert not (tmp_path / "fit.pdf").exists()

    pdf_in2 = _make_rot_pdf(tmp_path / "src2.pdf", [(200, 100, 90)])
    out2 = fit_to_media(pdf_in2, "iso_a4_210x297mm", 100, tmp_path / "fit2.pdf", page_rotations={})
    assert out2 == tmp_path / "fit2.pdf"
    rewritten_page = PdfReader(str(out2)).pages[0]
    _assert_fixed_a4(rewritten_page)
    assert _has_quarter_turn_ctm(rewritten_page)


def test_fit_to_media_ignores_out_of_range_keys(tmp_path: Path):
    """仅越界键直通；越界+合法键只旋转合法页内容，纸张仍全部固定。"""
    pdf_in = _make_rot_pdf(tmp_path / "src.pdf", [(595.28, 841.89, 0)] * 2)
    out = fit_to_media(pdf_in, "iso_a4_210x297mm", 100, tmp_path / "fit.pdf", page_rotations={99: 90})
    assert out == pdf_in

    pdf_in2 = _make_rot_pdf(tmp_path / "src2.pdf", [(200, 100, 0)] * 2)
    out2 = fit_to_media(pdf_in2, "iso_a4_210x297mm", 100, tmp_path / "fit2.pdf", page_rotations={1: 90, 99: 180})
    reader = PdfReader(str(out2))
    for page in reader.pages:
        _assert_fixed_a4(page)
    assert [_has_quarter_turn_ctm(page) for page in reader.pages] == [True, False]


def test_fit_to_media_rotates_before_fit(tmp_path: Path):
    """1200×300 转 90° 后按 300×1200 contain，缩放约 0.702，纸张不换向。

    若先 fit 后旋转，缩放会是 min(595.28/1200, 841.89/300, 1) ≈ 0.496。
    """
    pdf_in = _make_page_pdf(tmp_path / "src.pdf", 1200, 300)

    out = fit_to_media(pdf_in, "iso_a4_210x297mm", 100, tmp_path / "fit.pdf", page_rotations={1: 90})

    page = PdfReader(str(out)).pages[0]
    assert _cm_scale(out) == pytest.approx(0.702, abs=0.001)
    _assert_fixed_a4(page)


@pytest.mark.parametrize("deg", [0, 90, 180, 270])
def test_fit_to_media_user_rotation_transforms_content_inside_fixed_paper(tmp_path: Path, deg: int):
    """组合 CTM 把原始页面坐标顺时针旋转、contain 缩放并居中到固定 A4。"""
    pdf_in = _make_page_pdf(tmp_path / "src.pdf", 1200, 300)

    out = fit_to_media(
        pdf_in,
        "iso_a4_210x297mm",
        100,
        tmp_path / "fit.pdf",
        page_rotations={1: deg},
    )

    page = PdfReader(str(out)).pages[0]
    _assert_fixed_a4(page)
    fit_w, fit_h = (300.0, 1200.0) if deg in (90, 270) else (1200.0, 300.0)
    scale = min(595.28 / fit_w, 841.89 / fit_h, 1.0)
    points = [(0.0, 0.0), (1200.0, 0.0), (1200.0, 300.0), (0.0, 300.0), (163.0, 29.0)]
    ctm = _page_ctm(page)
    actual_points = [_apply_ctm(ctm, point) for point in points]
    for (x, y), actual in zip(points, actual_points):
        dx, dy = x - 600.0, y - 150.0
        rx, ry = {
            0: (dx, dy),
            90: (dy, -dx),
            180: (-dx, -dy),
            270: (-dy, dx),
        }[deg]
        expected = (297.64 + scale * rx, 420.945 + scale * ry)
        assert actual == pytest.approx(expected, abs=0.001)

    corners = actual_points[:4]
    xs, ys = [point[0] for point in corners], [point[1] for point in corners]
    assert max(xs) - min(xs) == pytest.approx(fit_w * scale, abs=0.001)
    assert max(ys) - min(ys) == pytest.approx(fit_h * scale, abs=0.001)
    assert (min(xs) + max(xs)) / 2 == pytest.approx(297.64, abs=0.001)
    assert (min(ys) + max(ys)) / 2 == pytest.approx(420.945, abs=0.001)
