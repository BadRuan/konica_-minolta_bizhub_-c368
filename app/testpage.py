# app/testpage.py
"""打印测试页 PDF 生成：手写 PDF 语法产出 A4 测试页，零新依赖。

ponytail: 页眉文字用 ASCII——手写 PDF 嵌不了中文字库；需要中文页眉时再换 pypdf+字体嵌入。
"""

from app.models import BusinessError

# A4 纵向（pt）
_PAGE_W, _PAGE_H = 595, 842

# sides → (页数, 各页页眉文字)
_VARIANTS = {
    "one-sided": (1, ["KONICA MINOLTA bizhub C368 - Print Test Page Front"]),
    "two-sided-long-edge": (
        2,
        [
            "KONICA MINOLTA bizhub C368 - Print Test Page Front",
            "KONICA MINOLTA bizhub C368 - Print Test Page Back Duplex long-edge",
        ],
    ),
}


def _page_content(title: str, variant: int) -> bytes:
    """一页的内容流：页眉文字 + 字号阶梯 + 线网格 + 灰阶渐变条。"""
    ops: list[str] = []
    # 页眉文字（Helvetica 标准字体）
    ops.append(f"BT /F1 18 Tf 50 790 Td ({title}) Tj ET")
    # 字号阶梯
    for i, size in enumerate((6, 9, 12, 16, 24)):
        ops.append(
            f"BT /F1 {size} Tf 50 {760 - i * 30} Td"
            f" (Size {size}pt ABCDEFG abcdefg 0123456789) Tj ET"
        )
    # 线网格：双面第二页网格更密（变体区分正反面）
    step = 40 if variant == 0 else 20
    ops.append("0.6 w 0.5 G")
    x = 50
    while x <= _PAGE_W - 50:
        ops.append(f"{x} 100 m {x} 500 l S")
        x += step
    y = 100
    while y <= 500:
        ops.append(f"50 {y} m {_PAGE_W - 50} {y} l S")
        y += step
    # 灰阶渐变条：20 格从黑到白（第二页反向）
    for i in range(20):
        gray = i / 19 if variant == 0 else 1 - i / 19
        ops.append(f"{gray:.2f} g {50 + i * 25} 40 25 40 re f")
    return "\n".join(ops).encode("ascii")


def _build_pdf(contents: list[bytes]) -> bytes:
    """按各页内容流组装手写 PDF：对象 1 目录、2 页树、3 字体，之后每页 2 个对象。"""
    n_pages = len(contents)
    page_ids = [4 + 2 * i for i in range(n_pages)]
    objs: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
    }
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs[2] = f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode("ascii")
    objs[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    for i, pid in enumerate(page_ids):
        objs[pid] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_PAGE_W} {_PAGE_H}]"
            f" /Resources << /Font << /F1 3 0 R >> >> /Contents {pid + 1} 0 R >>"
        ).encode("ascii")
        body = contents[i]
        objs[pid + 1] = (
            f"<< /Length {len(body)} >>\nstream\n".encode("ascii") + body + b"\nendstream"
        )
    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += f"{num} 0 obj\n".encode("ascii") + objs[num] + b"\nendobj\n"
    xref_pos = len(out)
    total = max(objs) + 1
    out += f"xref\n0 {total}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for num in range(1, total):
        out += f"{offsets[num]:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {total} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def generate_test_pdf(sides: str) -> bytes:
    """生成 A4 打印测试页 PDF：单面 1 页，双面 2 页（第二页网格灰阶变体）。"""
    if sides not in _VARIANTS:
        raise BusinessError(
            f"不支持的单双面选项：{sides}（测试页仅支持 one-sided / two-sided-long-edge）"
        )
    count, titles = _VARIANTS[sides]
    return _build_pdf([_page_content(titles[i], i) for i in range(count)])
