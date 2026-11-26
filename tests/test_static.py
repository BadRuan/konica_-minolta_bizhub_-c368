# tests/test_static.py
"""前端静态页测试：合并单页（状态在上、打印在下）、状态中文化、页脚版权与静态资源可达。"""

from fastapi.testclient import TestClient

from app.main import app

# 单页四个视图容器：打印（含设置）、预览、打印机状态、历史
# 打印 + 状态合并为同一页面（同一 HTML 文档、同一标签页），历史独立
VIEW_IDS = ("view-print", "view-preview", "view-status", "view-history")

FOOTER_COPYRIGHT = "© 2026 阮福民基于DeepSeek Harness开发"


def _index_html() -> str:
    r = TestClient(app).get("/")
    assert r.status_code == 200
    return r.text


def _app_js() -> str:
    r = TestClient(app).get("/static/app.js")
    assert r.status_code == 200
    return r.text


def test_index_served_with_pdfjs_and_views():
    r = TestClient(app).get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    html = r.text
    assert "pdf.js" in html          # 引用本地 vendor 的 pdf.js
    for view_id in VIEW_IDS:
        assert f'id="{view_id}"' in html


def test_footer_copyright_present():
    """页脚固定版权说明，按用户原文逐字（基于 + DeepSeek 拼写正确）。"""
    assert FOOTER_COPYRIGHT in _index_html()


def test_scale_percent_input_present():
    """打印设置含缩放比例输入框（10–400，默认 100），前端提交 scale_percent。"""
    html = _index_html()
    assert "缩放比例" in html
    assert 'id="scale-percent"' in html
    assert 'min="10"' in html
    assert 'max="400"' in html
    assert 'value="100"' in html
    js = _app_js()
    assert "scale_percent" in js


def test_status_and_print_merged_on_one_page():
    """状态与打印不再分标签：状态区在上、上传/打印区在同一 HTML 文档下方；历史仍独立。"""
    html = _index_html()
    # 没有“打印机状态”独立标签
    assert 'data-tab="status"' not in html
    # 状态区与打印区同一文档，且状态在上传输入之前（上方）
    status_pos = html.index('id="view-status"')
    upload_pos = html.index('id="file-input"')
    assert status_pos < upload_pos
    # 历史仍为独立视图 + 独立标签
    assert 'data-tab="history"' in html
    assert 'id="view-history"' in html
    # 打印标签激活时状态区与打印区同时可见（同属打印标签）
    assert 'data-tab="print"' in html


def test_no_media_supported_rendering():
    """支持纸张（media_supported）不在前端渲染。"""
    html = _index_html()
    js = _app_js()
    for source in (html, js):
        assert "media_supported" not in source
        assert "支持纸张" not in source


def test_status_i18n_chinese_mappings():
    """状态信息全部中文化：state / state_reasons / sides / 检查时间 / 离线标识。"""
    js = _app_js()
    # state 映射（含兜底）
    for token in ("空闲（就绪）", "打印中", "已停止", "未知"):
        assert token in js
    # 离线标识
    assert "离线/不可达" in js
    # state_reasons 中文映射（未识别原样展示的兜底逻辑在场）
    for token in ("其他报告", "墨粉不足", "缺纸", "卡纸"):
        assert token in js
    # sides_supported 中文
    for token in ("双面（长边翻页）", "双面（短边翻页）"):
        assert token in js
    # 检查时间本地格式标签
    assert "状态检查时间：" in js
    # 打印机型号名保留原文：直接渲染 API 返回的 name，不做任何翻译
    assert "escapeHtml(data.name)" in js


def test_static_app_js_served():
    r = TestClient(app).get("/static/app.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]


def test_static_style_css_served():
    r = TestClient(app).get("/static/style.css")
    assert r.status_code == 200
    assert "css" in r.headers["content-type"]
