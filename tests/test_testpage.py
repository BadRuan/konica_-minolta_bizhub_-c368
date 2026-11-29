# tests/test_testpage.py
"""打印测试页 PDF 生成测试：页数随 sides 变化、手写 PDF 结构合法可解析。"""

from io import BytesIO

from pypdf import PdfReader

from app.testpage import generate_test_pdf


def test_generate_test_pdf_pages():
    """单面 1 页、双面 2 页；%PDF 开头、xref 可被 pypdf 解析、A4 尺寸。"""
    one = generate_test_pdf("one-sided")
    two = generate_test_pdf("two-sided-long-edge")
    for data, pages in ((one, 1), (two, 2)):
        assert data.startswith(b"%PDF")
        # 页面对象写 "/Type /Page "（尾空格），与页树节点 "/Type /Pages" 区分
        assert data.count(b"/Type /Page ") == pages
        reader = PdfReader(BytesIO(data))  # 解析成功即手写 xref 正确
        assert len(reader.pages) == pages
        box = reader.pages[0].mediabox
        assert (box.width, box.height) == (595, 842)
    # 页眉文字为 ASCII（手写 PDF 不嵌中文字库）
    assert b"KONICA MINOLTA" in one
