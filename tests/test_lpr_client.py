# tests/test_lpr_client.py
"""LPR 兜底客户端测试：本地假 LPR 服务器验证 RFC 1179 帧格式（不连真机 515）。"""

import socket
import socketserver
import threading
import time

import pytest

from app.services import lpr_client
from app.services.lpr_client import LprError, submit


class _FakeLprHandler(socketserver.StreamRequestHandler):
    """按 RFC 1179 逐段读取：02 队列 → 控制文件 → 数据文件，各回 ack。"""

    def handle(self) -> None:
        srv = self.server  # type: ignore[attr-defined]
        srv.first = self.rfile.readline()            # 5.2: 02 Queue LF
        self.wfile.write(b"\x00")
        ctrl_line = self.rfile.readline()            # 6.2: 02 Count SP Name LF
        srv.ctrl_line = ctrl_line
        ctrl_count = int(ctrl_line[1:].split(b" ")[0])
        srv.control = self.rfile.read(ctrl_count)
        srv.ctrl_nul = self.rfile.read(1)
        self.wfile.write(b"\x00")
        data_line = self.rfile.readline()            # 6.3: 03 Count SP Name LF
        srv.data_line = data_line
        data_count = int(data_line[1:].split(b" ")[0])
        srv.data = self.rfile.read(data_count)
        srv.data_nul = self.rfile.read(1)
        self.wfile.write(b"\x00")


class _FakeLprServer(socketserver.ThreadingTCPServer):
    """多线程假 LPR 服务器（每连接一线程，退出不等待）。"""

    daemon_threads = True
    allow_reuse_address = True


def _start_server(handler=_FakeLprHandler) -> tuple[_FakeLprServer, int]:
    srv = _FakeLprServer(("127.0.0.1", 0), handler)
    for attr in ("first", "ctrl_line", "control", "ctrl_nul", "data_line", "data", "data_nul"):
        setattr(srv, attr, None)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def test_submit_sends_control_and_data():
    """提交作业：02 队列、控制文件（含 job name）、数据文件（PDF 字节）依次送达。"""
    srv, port = _start_server()
    try:
        pdf = b"%PDF-1.4 fake content for test"
        submit("127.0.0.1", port, pdf, "报告.pdf")
    finally:
        srv.shutdown()
        srv.server_close()

    # 5.2 接收作业命令：02 + 队列名 + LF
    assert srv.first == b"\x02lp\n"
    # 6.2 控制文件子命令：02 + 字节数 + SP + cfA 名 + LF，内容后跟 NUL
    assert srv.ctrl_line.startswith(b"\x02")
    assert b" cfA" in srv.ctrl_line
    assert srv.ctrl_line.endswith(b"\n")
    assert srv.ctrl_nul == b"\x00"
    # 控制流：必含 H/P，至少一个打印命令（o），job name 出现在控制流中
    assert b"H" in srv.control and b"P" in srv.control
    assert "报告.pdf".encode("utf-8") in srv.control
    # 6.3 数据文件子命令：03 + 字节数 + SP + dfA 名 + LF，内容为 PDF 字节
    assert srv.data_line.startswith(b"\x03")
    assert b" dfA" in srv.data_line
    assert srv.data == pdf
    assert srv.data_nul == b"\x00"


def test_submit_timeout_raises(monkeypatch):
    """服务器不回 ack → 超时抛 LprError（超时秒数用模块常量便于测试）。"""

    class _Blackhole(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.rfile.readline()
            time.sleep(3)

    srv, port = _start_server(_Blackhole)
    monkeypatch.setattr(lpr_client, "_SOCKET_TIMEOUT", 0.3)
    try:
        with pytest.raises(LprError):
            submit("127.0.0.1", port, b"%PDF", "x.pdf")
    finally:
        srv.shutdown()
        srv.server_close()


def test_submit_connection_refused_raises():
    """目标端口无人监听 → LprError（不是裸 OSError 泄漏）。"""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
    with pytest.raises(LprError):
        submit("127.0.0.1", free_port, b"%PDF", "x.pdf")
