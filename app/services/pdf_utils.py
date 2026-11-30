"""页面范围解析、PDF 抽页与页面尺寸归一工具。"""

from __future__ import annotations

import math
import re
import shutil
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

_MEDIA_MM_RE = re.compile(r"(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)mm")


class PageRangeError(ValueError):
    """页面范围表达式非法、越界或反序。"""


def parse_page_range(expr: str, page_count: int) -> list[int]:
    """解析 1-based 页面范围表达式，返回升序去重的页码列表。

    支持空串（= 全部页）、单页（``5``）、闭区间（``1-3``）、
    开区间（``4-`` 表示到末页）与逗号分隔的组合（``1-3,5,7-``）。

    Raises:
        PageRangeError: 格式非法、页码为 0、越界或区间反序。
    """
    text = expr.strip()
    if not text:
        return list(range(1, page_count + 1))
    selected: set[int] = set()
    for segment in text.split(","):
        segment = segment.strip()
        if not segment:
            raise PageRangeError(f"页面范围格式非法：{expr!r}（存在空段）")
        if "-" in segment:
            start_text, _, end_text = segment.partition("-")
            if not start_text.strip():
                raise PageRangeError(f"页面范围格式非法：{segment!r}（缺少起始页）")
            start = _to_page(start_text, expr)
            if not end_text.strip():
                # 开区间结束页为末页；起始页超过总页数属越界，不能报成反序
                if start > page_count:
                    raise PageRangeError(
                        f"页码越界：{segment!r}（总页数为 {page_count}）"
                    )
                end = page_count
            else:
                end = _to_page(end_text, expr)
            if start > end:
                raise PageRangeError(f"页面范围反序：{segment!r}（起始页大于结束页）")
            bounds = range(start, end + 1)
        else:
            bounds = (_to_page(segment, expr),)
        for page in bounds:
            if page < 1 or page > page_count:
                raise PageRangeError(
                    f"页码越界：{segment!r}（总页数为 {page_count}）"
                )
            selected.add(page)
    return sorted(selected)


def _to_page(text: str, expr: str) -> int:
    """把一段文本转为正整数页码，失败统一抛 PageRangeError。"""
    try:
        page = int(text.strip())
    except ValueError:
        raise PageRangeError(f"页面范围格式非法：{expr!r}（{text.strip()!r} 不是数字）") from None
    if page < 1:
        raise PageRangeError(f"页码必须从 1 开始：{page}")
    return page


def page_count(pdf: Path) -> int:
    """返回 PDF 的总页数。"""
    return len(PdfReader(str(pdf)).pages)


def extract_pages(pdf_in: Path, pages: list[int], pdf_out: Path) -> Path:
    """按 1-based 页码列表从 ``pdf_in`` 抽出页面写入 ``pdf_out``，返回输出路径。

    ``pages`` 为全量（升序覆盖全部页）时直接复制文件，避免重写 PDF。
    """
    reader = PdfReader(str(pdf_in))
    total = len(reader.pages)
    if pages == list(range(1, total + 1)):
        shutil.copyfile(pdf_in, pdf_out)
        return pdf_out
    writer = PdfWriter()
    for page in pages:
        if not 1 <= page <= total:
            raise PageRangeError(f"页码 {page} 超出范围 1-{total}")
        writer.add_page(reader.pages[page - 1])
    with pdf_out.open("wb") as fh:
        writer.write(fh)
    return pdf_out


def _media_points(media: str) -> tuple[float, float]:
    """把 media 名（如 ``iso_a4_210x297mm``）解析为 (宽 pt, 高 pt)。"""
    match = _MEDIA_MM_RE.search(media)
    if not match:
        raise ValueError(f"无法解析 media 尺寸：{media!r}")
    return (
        round(float(match.group(1)) / 25.4 * 72, 2),
        round(float(match.group(2)) / 25.4 * 72, 2),
    )


def fit_to_media(
    pdf_in: Path,
    media: str,
    scale_percent: int,
    pdf_out: Path,
    page_rotations: dict[int, int] | None = None,
) -> Path:
    """把 PDF 页面归一到 ``media`` 尺寸并应用缩放比例，写入 ``pdf_out`` 并返回路径。

    真机（bizhub C368）对页面尺寸与所选 media 不匹配的作业直接置 stopped，
    因此提交前必须归一：页面过大按 contain 等比缩小、内容整体居中，
    MediaBox 设为 media 精确尺寸；页面已匹配且无需缩放时返回原文件不重写。
    ``scale_percent`` 只缩放内容不改变 media 框（超过 100% 时溢出部分对称裁切）。

    ``page_rotations`` 逐页旋转内容（键=``pdf_in`` 的 1-based 页序，值 0/90/180/270）。
    重写时先把文件原有 /Rotate 折入内容，再把用户旋转、contain 缩放和居中合成一个
    CTM；MediaBox/CropBox 始终保持 media 固定方向，最终 /Rotate=0。90/270° 仅交换
    contain 计算的宽高。键超出实际页数或角度为 0 的条目忽略；映射为空（或全被
    忽略）且无需缩放时返回原文件不重写，零改动。

    Raises:
        ValueError: media 名无法解析出毫米尺寸（如 ``letter``）。
    """
    target_w, target_h = _media_points(media)
    reader = PdfReader(str(pdf_in))
    # 0° 与超页数条目忽略；非空有效旋转即需重写
    rotations = {
        page_no: angle
        for page_no, angle in (page_rotations or {}).items()
        if angle and 1 <= page_no <= len(reader.pages)
    }
    needs_fit = bool(rotations)
    for page in reader.pages:
        box = page.mediabox
        if (
            scale_percent != 100
            or abs(float(box.left)) > 0.05
            or abs(float(box.bottom)) > 0.05
            or abs(float(box.width) - target_w) > 0.05
            or abs(float(box.height) - target_h) > 0.05
        ):
            needs_fit = True
            break
    if not needs_fit:
        return pdf_in

    # clone_from 整体克隆后再变换（pypdf 要求页挂到 writer 上才能 add_transformation）
    writer = PdfWriter(clone_from=str(pdf_in))
    for page_no, page in enumerate(writer.pages, start=1):
        # 原有 /Rotate 先归一到内容；之后所有几何都基于未旋转的固定纸张。
        page.transfer_rotation_to_content()
        box = page.mediabox
        x0, y0 = float(box.left), float(box.bottom)
        w, h = float(box.width), float(box.height)
        cx, cy = x0 + w / 2, y0 + h / 2
        deg = rotations.get(page_no, 0)
        fit_w, fit_h = (h, w) if deg % 180 == 90 else (w, h)
        s = min(target_w / fit_w, target_h / fit_h, 1.0) * scale_percent / 100.0
        angle = math.radians(deg)
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        a, b, c, d = s * cos_a, -s * sin_a, s * sin_a, s * cos_a
        tx = target_w / 2 - a * cx - c * cy
        ty = target_h / 2 - b * cx - d * cy
        page.add_transformation((a, b, c, d, tx, ty))
        page.mediabox = RectangleObject([0, 0, target_w, target_h])
        page.cropbox = RectangleObject([0, 0, target_w, target_h])
        page.rotation = 0
    with pdf_out.open("wb") as fh:
        writer.write(fh)
    return pdf_out
