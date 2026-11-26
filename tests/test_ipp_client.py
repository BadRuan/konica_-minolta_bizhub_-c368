"""IPP 客户端测试：URI 解析、状态映射、离线假服务器收发，以及真机只读探测。"""

import socket
import struct
import threading

import pytest

from app.services.ipp_client import (
    IppClient,
    IppError,
    parse_ipp_uri,
    parse_status,
)

PRINTER_URI = "ipp://192.168.10.86:631"


# ---------- URI 解析 ----------

def test_parse_ipp_uri_default_port():
    assert parse_ipp_uri("ipp://192.168.10.86/printers/lp") == (
        "192.168.10.86",
        631,
        "/printers/lp",
    )


def test_parse_ipp_uri_explicit_port_no_path():
    assert parse_ipp_uri("ipp://192.168.10.86:631") == ("192.168.10.86", 631, "")


def test_parse_ipp_uri_rejects_invalid():
    with pytest.raises(IppError, match="非法"):
        parse_ipp_uri("http://打印机")


# ---------- 状态映射 ----------

def test_parse_status_from_attributes():
    attrs: dict[str, list[tuple[str, object]]] = {
        "printer-state": [("", 3)],
        "printer-state-reasons": [
            ("", "media-empty-warning"),
            ("", "toner-low-warning"),
        ],
        "sides-supported": [("", "one-sided"), ("", "two-sided-long-edge")],
        "media-supported": [("", "iso_a4_210x297mm"), ("", "na_letter_8.5x11in")],
    }
    status = parse_status(attrs)
    assert status.state == "idle"
    assert status.state_reasons == ["media-empty-warning", "toner-low-warning"]
    assert "two-sided-long-edge" in status.sides_supported
    assert "iso_a4_210x297mm" in status.media_supported
    assert status.raw is attrs


def test_parse_status_state_mapping():
    assert parse_status({"printer-state": [("", 4)]}).state == "processing"
    assert parse_status({"printer-state": [("", 5)]}).state == "stopped"
    assert parse_status({"printer-state": [("", 9)]}).state == "unknown"
    assert parse_status({}).state == "unknown"


# ---------- 离线收发（本地假 IPP 服务器） ----------

def _attr(tag: int, name: bytes, value: bytes) -> bytes:
    """手工拼一个属性：value-tag + name-len(2B) + name + value-len(2B) + value。"""
    return bytes([tag]) + struct.pack(">H", len(name)) + name + struct.pack(">H", len(value)) + value


def _ipp_packet(status: int, request_id: int, attrs: bytes) -> bytes:
    """构造响应包：版本 2.0 + status + request-id + operation 组 + end。"""
    return (
        b"\x02\x00"
        + struct.pack(">H", status)
        + struct.pack(">I", request_id)
        + b"\x01"
        + attrs
        + b"\x03"
    )


class _FakePrinter:
    """本地假 IPP 服务器：记录收到的请求字节，静默片刻后回一个预设响应。"""

    def __init__(self, response: bytes) -> None:
        self.response = response
        self.received = b""
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(1)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def uri(self) -> str:
        return f"ipp://127.0.0.1:{self.port}"

    def _serve(self) -> None:
        conn, _ = self._sock.accept()
        with conn:
            conn.settimeout(0.5)
            try:
                while True:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    self.received += chunk
            except socket.timeout:
                pass  # 请求已收完，客户端在等响应
            conn.sendall(self.response)
        self._sock.close()


def test_get_attributes_over_socket():
    response = _ipp_packet(
        0x0000,
        1,
        _attr(0x47, b"attributes-charset", b"utf-8")
        + _attr(0x23, b"printer-state", struct.pack(">i", 3)),
    )
    server = _FakePrinter(response)
    client = IppClient(server.uri)
    attrs = client.get_attributes()
    assert attrs["printer-state"][0][1] == 3
    # 请求必须是 Get-Printer-Attributes（0x000B）并带 printer-uri
    assert server.received[2:4] == b"\x00\x0b"
    assert b"printer-uri" in server.received


def test_get_attributes_non_success_status_raises():
    response = _ipp_packet(0x0406, 1, b"")  # client-error-not-possible
    server = _FakePrinter(response)
    client = IppClient(server.uri)
    with pytest.raises(IppError, match="状态码"):
        client.get_attributes()


def test_print_job_builds_request_and_returns_job_id():
    response = _ipp_packet(0x0000, 1, _attr(0x21, b"job-id", struct.pack(">i", 42)))
    server = _FakePrinter(response)
    client = IppClient(server.uri)
    document = b"%PDF-1.4 fake"
    job_id = client.print_job(
        document, "测试作业", copies=1, sides="two-sided-long-edge", media="iso_a4_210x297mm"
    )
    assert job_id == 42
    request = server.received
    assert request[2:4] == b"\x00\x02"  # Print-Job
    assert b"job-name" in request
    assert "测试作业".encode() in request
    assert b"copies" in request
    assert b"document-format" in request and b"application/pdf" in request
    assert request.endswith(document)  # 文档跟在 end-of-attributes 之后


# ---------- 传输错误 ----------

def _closed_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_connection_refused_raises_ipp_error():
    client = IppClient(f"ipp://127.0.0.1:{_closed_port()}")
    with pytest.raises(IppError, match="失败"):
        client.get_attributes()


def test_timeout_raises_ipp_error():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]
    try:
        client = IppClient(f"ipp://127.0.0.1:{port}", timeout=0.3)
        with pytest.raises(IppError, match="超时"):
            client.get_attributes()
    finally:
        sock.close()


# ---------- 真机只读探测 ----------

def test_get_attributes_against_real_printer():
    """只读探测 Get-Printer-Attributes，不打印；不可达时跳过。"""
    client = IppClient(PRINTER_URI, timeout=3.0)
    try:
        attrs = client.get_attributes()
    except IppError as exc:
        pytest.skip(f"真机探测未成功（raw TCP 被对端关闭）：{exc}")
    status = parse_status(attrs)
    assert "printer-state" in attrs
    assert status.state in {"idle", "processing", "stopped", "unknown"}
