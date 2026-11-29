# tests/test_no_static.py
"""后端去静态化测试：内置静态界面移除后，根路径与静态资源均不再由后端提供（404）。"""

from fastapi.testclient import TestClient

from app.main import app


def test_root_returns_404():
    """GET / 不再提供单页界面（界面由 Vue 前端容器提供）。"""
    r = TestClient(app).get("/")
    assert r.status_code == 404


def test_static_app_js_returns_404():
    """GET /static/app.js 不再提供静态资源。"""
    r = TestClient(app).get("/static/app.js")
    assert r.status_code == 404
