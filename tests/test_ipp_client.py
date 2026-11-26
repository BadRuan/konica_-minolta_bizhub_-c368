"""IPP 客户端测试：URI 解析、状态映射、离线假 HTTP 服务器收发，以及真机只读探测。"""

import http.server
import socket
import struct
import threading

import pytest

from app.services.ipp_client import (
    IppClient,
    IppError,
    IppTransportError,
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


def test_parse_ipp_uri_rejects_non_numeric_port():
    """ipp://host:abc 的端口必须转成 IppError，而不是泄漏 ValueError。"""
    with pytest.raises(IppError, match="非法"):
        parse_ipp_uri("ipp://192.168.10.86:abc")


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


# ---------- 离线收发（本地假 IPP-over-HTTP 服务器） ----------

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


class _FakeHttpPrinter:
    """本地假 IPP-over-HTTP 服务器：记录请求行/头/体，回一个预设 IPP 响应。"""

    def __init__(self, response: bytes, status: int = 200) -> None:
        self.response = response
        self.status = status
        self.method = ""
        self.path = ""
        self.headers: dict[str, str] = {}
        self.received = b""  # 请求体（IPP 字节）
        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass  # 测试保持安静

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                outer.method = self.command
                outer.path = self.path
                outer.headers = {k.lower(): v for k, v in self.headers.items()}
                outer.received = self.rfile.read(length)
                body = outer.response
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/ipp")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def uri(self) -> str:
        return f"ipp://127.0.0.1:{self.port}"


def test_get_attributes_posts_ipp_over_http():
    response = _ipp_packet(
        0x0000,
        1,
        _attr(0x47, b"attributes-charset", b"utf-8")
        + _attr(0x23, b"printer-state", struct.pack(">i", 3)),
    )
    server = _FakeHttpPrinter(response)
    client = IppClient(server.uri)
    attrs = client.get_attributes()
    # HTTP 传输契约：POST + Content-Type: application/ipp + 精确 Content-Length
    assert server.method == "POST"
    assert server.headers.get("content-type") == "application/ipp"
    assert int(server.headers.get("content-length", "0")) == len(server.received)
    assert server.path == "/"  # URI 无 path 时默认 POST 到 /
    # 请求体必须是 Get-Printer-Attributes（0x000B）并带 printer-uri
    assert server.received[2:4] == b"\x00\x0b"
    assert b"printer-uri" in server.received
    # 响应体被解码为属性
    assert attrs["printer-state"][0][1] == 3


def test_post_uses_path_from_uri():
    response = _ipp_packet(0x0000, 1, b"")
    server = _FakeHttpPrinter(response)
    client = IppClient(f"{server.uri}/printers/lp")
    client.get_attributes()
    assert server.path == "/printers/lp"


def test_printer_uri_gets_root_path_when_uri_has_none():
    response = _ipp_packet(0x0000, 1, b"")
    server = _FakeHttpPrinter(response)
    client = IppClient(server.uri)  # uri 无 path（形如 ipp://host:631）
    client.get_attributes()
    # C368 对“显式端口 + 空路径”的 printer-uri 回 0x0406，请求里必须补上根路径 /
    assert (server.uri + "/").encode() in server.received


def test_get_attributes_non_success_status_raises():
    response = _ipp_packet(0x0406, 1, b"")  # client-error-not-possible
    server = _FakeHttpPrinter(response)
    client = IppClient(server.uri)
    with pytest.raises(IppError, match="状态码"):
        client.get_attributes()


def test_http_non_200_raises_ipp_error():
    """HTTP 非 200（如 500）必须抛 IppError，且消息含中文说明。"""
    server = _FakeHttpPrinter(b"internal error", status=500)
    client = IppClient(server.uri)
    with pytest.raises(IppError, match="HTTP 500") as exc_info:
        client.get_attributes()
    assert "预期" in str(exc_info.value)  # 中文说明


def test_non_ipp_body_raises_ipp_error():
    """HTTP 200 但响应体不是 IPP 报文时必须抛 IppError。"""
    server = _FakeHttpPrinter(b"not ipp")
    client = IppClient(server.uri)
    with pytest.raises(IppError, match="无法解码"):
        client.get_attributes()


def test_print_job_builds_request_and_returns_job_id():
    response = _ipp_packet(0x0000, 1, _attr(0x21, b"job-id", struct.pack(">i", 42)))
    server = _FakeHttpPrinter(response)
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
    # 整个请求体（IPP + 文档）必须与 Content-Length 一致
    assert int(server.headers.get("content-length", "0")) == len(request)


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


def test_connection_refused_raises_transport_error():
    """连接被拒属传输失败：必须抛 IppTransportError（IppError 子类）。"""
    client = IppClient(f"ipp://127.0.0.1:{_closed_port()}")
    with pytest.raises(IppTransportError):
        client.get_attributes()


def test_protocol_error_stays_base_ipp_error():
    """协议层失败（IPP 非零状态码）必须抛基类 IppError，而非传输子类。"""
    server = _FakeHttpPrinter(_ipp_packet(0x0406, 1, b""))
    client = IppClient(server.uri)
    with pytest.raises(IppError) as exc_info:
        client.get_attributes()
    assert type(exc_info.value) is IppError
    assert not isinstance(exc_info.value, IppTransportError)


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


def test_empty_http_body_raises_ipp_error():
    server = _FakeHttpPrinter(b"")
    client = IppClient(server.uri)
    with pytest.raises(IppError, match="空响应"):
        client.get_attributes()


# ---------- 真机只读探测 ----------

def test_get_attributes_against_real_printer():
    """只读探测 Get-Printer-Attributes（IPP-over-HTTP），不打印；不可达时跳过。"""
    client = IppClient(PRINTER_URI, timeout=3.0)
    try:
        attrs = client.get_attributes()
    except IppTransportError as exc:
        # 只在打印机不可达（传输失败）时跳过；协议失败必须让测试失败
        pytest.skip(f"真机不可达：{exc}")
    status = parse_status(attrs)
    assert "printer-state" in attrs
    assert status.state in {"idle", "processing", "stopped", "unknown"}
