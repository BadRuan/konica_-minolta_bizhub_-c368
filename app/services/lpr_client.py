# app/services/lpr_client.py
"""LPR（RFC 1179）兜底提交客户端。

Task 8 落地真实实现；此占位保证 Task 7 的降级链路可被测试与调用。
"""

import logging

logger = logging.getLogger(__name__)


class LprError(Exception):
    """LPR 提交失败（业务异常，消息面向用户）。"""


def submit(host: str, port: int, pdf_bytes: bytes, job_name: str) -> None:
    """把 PDF 作为 LPR 数据文件提交到 ``host:port``；失败抛 ``LprError``。"""
    raise LprError(f"LPR 兜底提交尚未实现（Task 8），目标 {host}:{port}")
