# tests/test_static.py
"""前端静态页测试：合并单页（状态在上、打印在下）、状态中文化、历史表格改进、页脚版权与静态资源可达。"""

import re

from fastapi.testclient import TestClient

from app.main import app

# 单页四个视图容器：打印（含设置）、预览、打印机状态、历史
# 打印 + 状态合并为同一页面（同一 HTML 文档、同一标签页），历史独立
VIEW_IDS = ("view-print", "view-preview", "view-status", "view-history")

FOOTER_COPYRIGHT = "版权所有 © 2026 阮福民 基于DeepSeek Harness 开发"


def _index_html() -> str:
    r = TestClient(app).get("/")
    assert r.status_code == 200
    return r.text


def _app_js() -> str:
    r = TestClient(app).get("/static/app.js")
    assert r.status_code == 200
    return r.text


def _style_css() -> str:
    r = TestClient(app).get("/static/style.css")
    assert r.status_code == 200
    return r.text


def test_static_assets_sent_no_cache():
    """静态资源与首页必须带 no-cache：否则浏览器缓存旧 app.js 造成历史表格列错位。"""
    client = TestClient(app)
    for path in ("/", "/static/app.js", "/static/style.css"):
        r = client.get(path)
        assert r.status_code == 200
        assert "no-cache" in r.headers.get("cache-control", ""), path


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
    # 检查时间本地格式标签
    assert "状态检查时间：" in js
    # 打印机型号名保留原文：直接渲染 API 返回的 name，不做任何翻译
    assert "escapeHtml(data.name)" in js


def test_status_no_sides_rendering():
    """状态区不再渲染单双面能力：sides_supported 只留后端 API，前端状态区不显示。"""
    html = _index_html()
    js = _app_js()
    for source in (html, js):
        assert "sides_supported" not in source
        assert "支持单双面" not in source


def test_status_reason_merged_into_state_line():
    """状态原因不再单独成行：有信息的原因合并进状态行，无信息占位（none/other-report）过滤，检查时间仍渲染。"""
    js = _app_js()
    assert "状态原因：" not in js, "不应再有独立的「状态原因」渲染"
    assert "（原因：" in js, "有信息的原因应合并进状态行（防止信息遗漏）"
    state_line = next(ln for ln in js.splitlines() if "STATE_TEXT[data.state]" in ln)
    assert "reasonSuffix" in state_line, "合并结果必须出现在状态行模板中"
    time_line = next(ln for ln in js.splitlines() if "状态检查时间：" in ln)
    assert "状态原因" not in time_line, "检查时间行不应再带状态原因"
    # 无信息占位被过滤：常态 other-report 不与「空闲（就绪）」重复展示
    assert '"none"' in js and '"other-report"' in js
    css = _style_css()
    assert ".kv-split" in css


def test_status_checked_at_same_row_right():
    """状态检查时间与状态同行、靠右（kv-split 一左一右）。"""
    js = _app_js()
    time_line = next(ln for ln in js.splitlines() if "状态检查时间：" in ln)
    assert "kv-split" in time_line, "检查时间须在同一 kv-split 行内（与状态同行）"
    assert "STATE_TEXT[data.state]" in time_line, "状态与检查时间必须出现在同一源行"


def test_history_status_one_line_and_spacing():
    """历史状态列不换行（一行显示）；表格与上方「刷新」按钮保持间距。"""
    css = _style_css()
    status_rule = css[css.index("#history-table td:last-child") :]
    assert "white-space: nowrap" in status_rule.split("}")[0], "状态列须 nowrap 一行显示"
    table_rule = css[css.index("#history-table {") :] if "#history-table {" in css else ""
    assert "margin-top" in table_rule.split("}")[0], "表格须与上方按钮留出间距"


def test_history_table_has_sequence_column():
    """历史表头最左为「序号」列；占位列数同步为 9（打印机列已删）；序号按行序生成（最新 = 1）。"""
    html = _index_html()
    assert "<th>序号</th>" in html
    assert html.index("<th>序号</th>") < html.index("<th>文件名</th>")
    assert 'colspan="9"' in html
    js = _app_js()
    assert "${index + 1}" in js, "序号按行序生成，最新一条为 1"
    assert js.count('colspan="9"') >= 2, "空状态与错误行都应跨 9 列"


def test_history_status_chinese():
    """历史「状态」列内容中文化：submitted→已提交、failed→失败，未知值原样兜底。"""
    js = _app_js()
    assert "STATUS_TEXT" in js
    for token in ("已提交", "失败"):
        assert token in js
    assert "STATUS_TEXT[item.status]" in js, "状态列应经映射渲染"


def test_history_no_printer_column():
    """历史删除「打印机」列（仅一台打印机）：表头、行单元格与占位列数同步。"""
    html = _index_html()
    js = _app_js()
    assert "<th>打印机</th>" not in html, "表头不应再有打印机列"
    assert "item.printer" not in js, "行模板不应再渲染打印机单元格"


def test_history_empty_state_centered():
    """历史无记录时「暂无记录」在表格区域内水平垂直居中。"""
    html = _index_html()
    js = _app_js()
    for source in (html, js):
        line = next(ln for ln in source.splitlines() if "暂无记录" in ln)
        assert "empty-cell" in line, "空状态单元格应带 empty-cell class"
    css = _style_css()
    assert ".empty-cell" in css
    assert "text-align: center" in css


def test_history_time_shows_full_datetime():
    """历史时间列展示完整「日期+时间点」（YYYY-MM-DD HH:MM:SS，含秒），不截断成时分。"""
    js = _app_js()
    assert "formatCheckedAt(item.submitted_at)" in js, "历史时间应走完整日期时间格式化"
    # 格式化函数输出含年-月-日 时:分:秒（秒不可丢）
    fmt_line = next(ln for ln in js.splitlines() if "p(d.getSeconds())" in ln)
    assert "p(d.getHours())" in fmt_line and "p(d.getMinutes())" in fmt_line


def test_history_zebra_striping():
    """历史多行数据隔行斑马纹（tr:nth-child(even) 底色）。"""
    css = _style_css()
    assert "tbody tr:nth-child(even)" in css


def test_page_range_supports_open_interval():
    """前端 parsePageRange 与后端同语义：支持开区间 `4-`（到末页）的正则分支。"""
    js = _app_js()
    assert r"^(\d+)-$" in js, "app.js 应有开区间 4- 分支（与后端 parse_page_range 一致）"


def test_copies_integer_validation_before_submit():
    """份数提交前校验 1–999 整数（分数/越界不发请求），与缩放同款提示风格。"""
    js = _app_js()
    assert "Number.isInteger(copies)" in js, "份数应走 Number.isInteger 校验"
    assert "份数必须是 1–999 的整数" in js, "非法份数应有中文提示且不发请求"


def test_static_app_js_served():
    r = TestClient(app).get("/static/app.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]


def test_static_style_css_served():
    r = TestClient(app).get("/static/style.css")
    assert r.status_code == 200
    assert "css" in r.headers["content-type"]


def test_nav_shares_centered_content_block():
    """宽屏下导航与正文共用同一居中板块：topbar 内层与 main 同 max-width 且水平居中，导航项在其内左右排布。"""
    html = _index_html()
    # 导航（tabs）位于 topbar 的居中内层容器内
    assert 'class="topbar-inner"' in html, "topbar 应有居中内层容器"
    inner_pos = html.index('class="topbar-inner"')
    assert html.index('<header class="topbar">') < inner_pos
    assert inner_pos < html.index('class="tabs"'), "导航须位于居中内层内"
    css = _style_css()
    # 内层与正文 main 共用同一 max-width（同一个居中板块宽度）
    main_max = re.search(r"main\s*\{[^}]*max-width:\s*([^;]+);", css).group(1).strip()
    inner_rule = re.search(r"\.topbar-inner\s*\{([^}]*)\}", css).group(1)
    assert f"max-width: {main_max}" in inner_rule, "导航内层须与正文同 max-width"
    assert "margin: 0 auto" in inner_rule, "导航内层须水平居中"
    assert "space-between" in inner_rule, "导航项在居中板块内左右排布"
