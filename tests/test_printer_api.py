# tests/test_printer_api.py
"""打印机状态 API 测试：在线解析、IPP 失败降级 200、真机只读。"""

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.services.ipp_client import IppClient, IppTransportError, parse_status

_ATTRS = {
    "printer-name": [("printer-name", "bizhub C368")],
    "printer-state": [("printer-state", 3)],
    "printer-state-reasons": [("printer-state-reasons", "none")],
    "media-supported": [
        ("media-supported", "iso_a4_210x297mm"),
        ("", "iso_a3_297x420mm"),
    ],
    "sides-supported": [
        ("sides-supported", "one-sided"),
        ("", "two-sided-long-edge"),
    ],
}


def test_status_online_parses_attributes(monkeypatch):
    """IPP 正常返回：属性映射为 name/online/state/多值列表/checked_at。"""
    monkeypatch.setattr(IppClient, "get_attributes", lambda self: _ATTRS)
    r = TestClient(app).get("/api/printer/status")
    assert r.status_code == 200
    body = r.json()
    assert body["online"] is True
    assert body["name"] == "bizhub C368"
    assert body["state"] == "idle"
    assert body["state_reasons"] == ["none"]
    assert body["media_supported"] == ["iso_a4_210x297mm", "iso_a3_297x420mm"]
    assert body["sides_supported"] == ["one-sided", "two-sided-long-edge"]
    assert body["checked_at"]          # ISO 时间戳，前端展示“检查于”


def test_status_offline_returns_200_with_error(monkeypatch):
    """IPP 不可达（OSError）→ HTTP 200 + online=false + error，前端好展示。"""

    def _boom(self):
        raise OSError("网络不可达")

    monkeypatch.setattr(IppClient, "get_attributes", _boom)
    r = TestClient(app).get("/api/printer/status")
    assert r.status_code == 200
    body = r.json()
    assert body["online"] is False
    assert "error" in body and body["error"]


def test_status_real_printer_readonly():
    """真机只读用例：Get-Printer-Attributes；不可达则 skip（绝不写打印机）。"""
    try:
        attrs = IppClient(settings.printer_uri).get_attributes()
    except IppTransportError as exc:
        pytest.skip(f"打印机不可达：{exc}")
    status = parse_status(attrs)
    assert status.state in {"idle", "processing", "stopped", "unknown"}
