# app/services/lpr_client.py
"""LPR（RFC 1179）兜底提交客户端：IPP 不可用时把 PDF 直接交给打印机的 lpd。"""

import getpass
import logging
import socket
import uuid

from app.config import settings

logger = logging.getLogger(__name__)

# 单条连接的收发超时秒数；测试用 monkeypatch 覆盖以加速
_SOCKET_TIMEOUT = 5.0


class LprError(Exception):
    """LPR 提交失败（业务异常，消息面向用户）。"""


def submit(host: str, port: int, pdf_bytes: bytes, job_name: str) -> None:
    """按 RFC 1179 把 PDF 提交到 ``host:port`` 的 LPR 队列；失败抛 ``LprError``。"""
    queue = settings.lpr_queue
    job_no = str(uuid.uuid4().int % 1000).zfill(3)
    host_tag = socket.gethostname().replace(" ", "")[:20]
    cf_name = f"cfA{job_no}{host_tag}"   # 控制文件名（RFC 1179 §6.2 约定）
    df_name = f"dfA{job_no}{host_tag}"   # 数据文件名（§6.3 约定）
    control = _build_control(job_name)

    try:
        with socket.create_connection((host, port), timeout=_SOCKET_TIMEOUT) as sock:
            # 5.2 接收作业命令，等 ack
            sock.sendall(b"\x02" + queue.encode("ascii") + b"\n")
            _expect_ack(sock, "接收作业")
            # 6.2 控制文件：子命令行 + 内容 + NUL + ack
            sock.sendall(
                b"\x02" + str(len(control)).encode("ascii") + b" "
                + cf_name.encode("ascii") + b"\n"
            )
            sock.sendall(control)
            sock.sendall(b"\x00")
            _expect_ack(sock, "控制文件")
            # 6.3 数据文件：子命令行 + 内容 + NUL + ack
            sock.sendall(
                b"\x03" + str(len(pdf_bytes)).encode("ascii") + b" "
                + df_name.encode("ascii") + b"\n"
            )
            sock.sendall(pdf_bytes)
            sock.sendall(b"\x00")
            _expect_ack(sock, "数据文件")
    except LprError:
        raise
    except TimeoutError as exc:
        raise LprError(f"LPR 连接 {host}:{port} 超时（{_SOCKET_TIMEOUT} 秒）") from exc
    except OSError as exc:
        raise LprError(f"LPR 连接 {host}:{port} 失败：{exc}") from exc
    logger.info(
        "LPR 已提交作业：host=%s queue=%s job_name=%s 大小=%d 字节",
        host, queue, job_name, len(pdf_bytes),
    )


def _build_control(job_name: str) -> bytes:
    """构造控制文件（§7）：H/P 必含，o 为打印命令，job name 进入控制流。

    注：计划里的 c（copies）在 RFC 1179 中是 “plot CIF” 且 submit 无 copies 入参，
    故不写入；副本数由 IPP 路径的 copies 参数负责。
    """
    safe_name = " ".join(job_name.split())[:99]   # 去掉换行，防控制行注入
    lines = [
        f"H{socket.gethostname()[:31]}",            # §7.2 责任主机（必含）
        f"P{_user()[:31]}",                         # §7.8 责任用户（必含）
        f"J{safe_name}",                            # §7.4 作业名
        f"N{safe_name[:131]}",                      # §7.7 源文件名
        f"o{safe_name[:79]}",                       # §7.24 按 PostScript 打印
        "W132",                                     # §7.12 输出宽度
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _user() -> str:
    """当前用户名（拿不到时回退 lan-print）。"""
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "lan-print"


def _expect_ack(sock: socket.socket, stage: str) -> None:
    """读一字节 ack：0x00 通过，其它/断开抛 ``LprError``。"""
    ack = sock.recv(1)
    if ack == b"\x00":
        return
    if not ack:
        raise LprError(f"LPR {stage}：服务器在确认前关闭了连接")
    raise LprError(f"LPR {stage}：服务器拒绝（ack=0x{ack[0]:02X}）")
