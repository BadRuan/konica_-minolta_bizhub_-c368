# tests/test_static.py
"""前端静态页测试：首页（含 pdf.js 引用与四个视图）与静态资源可达。"""

from fastapi.testclient import TestClient

from app.main import app

# 单页四个视图容器：打印（含设置）、预览、打印机状态、历史
VIEW_IDS = ("view-print", "view-preview", "view-status", "view-history")


def test_index_served_with_pdfjs_and_views():
    r = TestClient(app).get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    html = r.text
    assert "pdf.js" in html          # 引用本地 vendor 的 pdf.js
    for view_id in VIEW_IDS:
        assert f'id="{view_id}"' in html


def test_static_app_js_served():
    r = TestClient(app).get("/static/app.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]


def test_static_style_css_served():
    r = TestClient(app).get("/static/style.css")
    assert r.status_code == 200
    assert "css" in r.headers["content-type"]
