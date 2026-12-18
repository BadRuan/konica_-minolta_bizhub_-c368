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


# —— 打印机 MAC 发现接入（2026-12-18，只增用例，既有断言未改）——

from app.services.discovery import PrinterLocation  # noqa: E402  （追加导入）

_TARGET_MAC = "00:20:6b:b6:78:54"


def _location(ip: str = "10.0.0.9") -> PrinterLocation:
    return PrinterLocation(
        ip=ip,
        mac=_TARGET_MAC,
        source="snmp",
        discovered_at="2026-12-18T12:00:00+08:00",
        last_scan_at="2026-12-18T12:00:00+08:00",
        last_scan_ok=True,
        last_scan_error=None,
    )


def _summary(location: PrinterLocation) -> dict[str, object]:
    return {
        "ip": location.ip,
        "mac": location.mac,
        "source": location.source,
        "discovered_at": location.discovered_at,
        "last_scan_at": location.last_scan_at,
        "last_scan_ok": location.last_scan_ok,
        "last_scan_error": location.last_scan_error,
    }


class _ReadyDiscovery:
    """已有发现结果：在线响应携带 printer_ip / printer_mac / discovery。"""

    def __init__(self, location: PrinterLocation) -> None:
        self.location = location

    def ipp_uri(self) -> str:
        return f"ipp://{self.location.ip}:631"

    def lpr_host(self) -> str:
        return self.location.ip

    def refresh(self) -> PrinterLocation:
        return self.location

    def printer_ip(self) -> str:
        return self.location.ip

    def printer_mac(self) -> str:
        return self.location.mac

    def summary(self) -> dict[str, object]:
        return _summary(self.location)


class _RefreshingDiscovery:
    """首次查询离线：refresh 后才拿到新 IP，重试仍失败，返回最后已知位置。"""

    def __init__(self, location: PrinterLocation) -> None:
        self.location = location
        self.refresh_calls = 0

    def ipp_uri(self) -> str:
        return (
            f"ipp://{self.location.ip}:631"
            if self.refresh_calls
            else settings.printer_uri
        )

    def lpr_host(self) -> str:
        return self.location.ip

    def refresh(self) -> PrinterLocation:
        self.refresh_calls += 1
        return self.location

    def printer_ip(self) -> str:
        return self.location.ip if self.refresh_calls else "192.168.10.86"

    def printer_mac(self) -> str:
        return self.location.mac

    def summary(self) -> dict[str, object] | None:
        return _summary(self.location) if self.refresh_calls else None


def test_status_online_includes_discovery_fields(monkeypatch):
    """在线响应追加 printer_ip/printer_mac/discovery，旧字段全部保留。"""
    monkeypatch.setattr(
        "app.api.printer.get_discovery", lambda: _ReadyDiscovery(_location())
    )
    monkeypatch.setattr(IppClient, "get_attributes", lambda self: _ATTRS)
    r = TestClient(app).get("/api/printer/status")
    assert r.status_code == 200
    body = r.json()
    assert body["online"] is True
    assert body["name"] == "bizhub C368"
    assert body["state"] == "idle"
    assert body["printer_ip"] == "10.0.0.9"
    assert body["printer_mac"] == _TARGET_MAC
    assert body["discovery"]["ip"] == "10.0.0.9"
    assert body["discovery"]["source"] == "snmp"
    assert body["discovery"]["last_scan_ok"] is True
    assert body["checked_at"]


def test_status_offline_refreshes_and_returns_last_known(monkeypatch):
    """离线触发一次 refresh，返回最后已知 IP/MAC/discovery，仍为 HTTP 200。"""
    service = _RefreshingDiscovery(_location())

    def _boom(self):
        raise OSError("网络不可达")

    monkeypatch.setattr("app.api.printer.get_discovery", lambda: service)
    monkeypatch.setattr(IppClient, "get_attributes", _boom)
    r = TestClient(app).get("/api/printer/status")
    assert r.status_code == 200
    body = r.json()
    assert body["online"] is False
    assert body["error"]
    assert service.refresh_calls == 1
    assert body["printer_ip"] == "10.0.0.9"
    assert body["printer_mac"] == _TARGET_MAC
    assert body["discovery"]["ip"] == "10.0.0.9"
    assert body["checked_at"]


def test_status_refresh_error_does_not_500(monkeypatch):
    """发现刷新抛错只记录日志，不把离线状态查询变成 500。"""

    class _BrokenDiscovery:
        def ipp_uri(self) -> str:
            return settings.printer_uri

        def lpr_host(self) -> str:
            return settings.lpr_host

        def refresh(self) -> None:
            raise RuntimeError("扫描器崩溃")

        def printer_ip(self) -> str:
            return "192.168.10.86"

        def printer_mac(self) -> str:
            return _TARGET_MAC

        def summary(self) -> None:
            return None

    def _boom(self):
        raise OSError("网络不可达")

    monkeypatch.setattr("app.api.printer.get_discovery", lambda: _BrokenDiscovery())
    monkeypatch.setattr(IppClient, "get_attributes", _boom)
    r = TestClient(app).get("/api/printer/status")
    assert r.status_code == 200
    body = r.json()
    assert body["online"] is False
    assert body["error"]
    assert body["printer_ip"] == "192.168.10.86"
    assert body["discovery"] is None
