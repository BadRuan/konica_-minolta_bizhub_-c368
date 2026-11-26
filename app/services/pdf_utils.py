"""页面范围解析、PDF 抽页与缩放工具。"""

from __future__ import annotations

import shutil
from pathlib import Path

from pypdf import PdfReader, PdfWriter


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


def scale_pdf(pdf_in: Path, scale_percent: int, pdf_out: Path) -> Path:
    """按百分比缩放 PDF：页面内容与页面尺寸同比例变化，写入 ``pdf_out`` 并返回路径。

    使用 pypdf 的 ``PageObject.scale_by``（内容做 CTM 变换、各页面框同步缩放）。
    ``scale_percent == 100`` 时调用方应跳过本函数，避免无谓重写。
    """
    factor = scale_percent / 100.0
    reader = PdfReader(str(pdf_in))
    writer = PdfWriter()
    for page in reader.pages:
        page.scale_by(factor)
        writer.add_page(page)
    with pdf_out.open("wb") as fh:
        writer.write(fh)
    return pdf_out
