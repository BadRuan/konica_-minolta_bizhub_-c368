"""IPP 客户端：IPP-over-HTTP 直连打印机，支持状态查询（Get-Printer-Attributes）与 Print-Job 提交。"""

import http.client
import logging
from dataclasses import dataclass
from urllib.parse import urlparse

from app.services.ipp_codec import IppResponse, decode_response, encode_operation

logger = logging.getLogger(__name__)

OP_PRINT_JOB = 0x0002
OP_GET_PRINTER_ATTRIBUTES = 0x000B

# IPP printer-state 枚举 → 本地状态词
_STATE_BY_ENUM = {3: "idle", 4: "processing", 5: "stopped"}


class IppError(Exception):
    """IPP 客户端错误：网络传输或 IPP 协议失败，携带中文说明。"""


class IppTransportError(IppError):
    """IPP 传输层错误：连接/超时/HTTP 层失败（打印机不可达），用于真机测试的跳过判定。"""


@dataclass
class PrinterStatus:
    """打印机状态：由 Get-Printer-Attributes 的属性映射而来。"""

    state: str
    state_reasons: list[str]
    media_supported: list[str]
    sides_supported: list[str]
    raw: dict[str, list[tuple[str, object]]]


def parse_ipp_uri(uri: str) -> tuple[str, int, str]:
    """解析 IPP URI 为 (host, port, path)，缺省端口按 631 处理。"""
    parsed = urlparse(uri)
    if parsed.scheme not in ("ipp", "ipps") or not parsed.hostname:
        raise IppError(f"非法的 IPP URI：{uri}")
    try:
        port = parsed.port
    except ValueError as exc:
        # 非数字端口（ipp://host:abc）由 urlparse 抛 ValueError，这里统一转成 IppError
        raise IppError(f"非法的 IPP URI（端口无效）：{uri}") from exc
    return parsed.hostname, port or 631, parsed.path


def parse_status(attributes: dict[str, list[tuple[str, object]]]) -> PrinterStatus:
    """把 Get-Printer-Attributes 的属性字典映射为 PrinterStatus。"""
    state_value = _values(attributes, "printer-state")
    if state_value and isinstance(state_value[0], int):
        state = _STATE_BY_ENUM.get(state_value[0], "unknown")
    else:
        state = "unknown"
    return PrinterStatus(
        state=state,
        state_reasons=_string_values(attributes, "printer-state-reasons"),
        media_supported=_string_values(attributes, "media-supported"),
        sides_supported=_string_values(attributes, "sides-supported"),
        raw=attributes,
    )


class IppClient:
    """IPP 客户端：每次请求新建一条 HTTP 连接（IPP-over-HTTP POST），同步收发。"""

    def __init__(self, uri: str, timeout: float = 5.0) -> None:
        """uri 形如 ipp://host:631/path；timeout 为单次连接/收发的超时秒数。"""
        self.uri = uri
        self.host, self.port, path = parse_ipp_uri(uri)
        self._path = path or "/"  # URI 未给 path 时 POST 到根路径
        # C368 拒绝"显式端口 + 空路径"的 printer-uri（回 0x0406），与 POST 路径同样补根路径
        self._printer_uri = uri if path else f"{uri}/"
        self.timeout = timeout
        self._request_id = 0

    def get_attributes(self) -> dict[str, list[tuple[str, object]]]:
        """Get-Printer-Attributes（只读）：查询打印机属性，返回解码后的属性字典。"""
        resp = self._request(OP_GET_PRINTER_ATTRIBUTES, {
            "attributes-charset": "utf-8",
            "attributes-natural-language": "zh-cn",
            "printer-uri": self._printer_uri,
        })
        return resp.attributes

    def print_job(
        self, pdf_bytes: bytes, job_name: str, *, copies: int, sides: str, media: str
    ) -> int:
        """Print-Job：提交 PDF 打印作业，返回 job-id。"""
        # job-name 按 RFC 8011 属 operation 组；copies/sides/media 属 Job Template，
        # 由 encode_operation 编入独立的 0x02 job-attributes 组。
        # value-tag 必须精确（job-name=name 0x42、document-format=mime 0x49），
        # 编成 keyword(0x44) 会被 bizhub C368 拒收 0x0029。
        resp = self._request(
            OP_PRINT_JOB,
            {
                "attributes-charset": "utf-8",
                "attributes-natural-language": "zh-cn",
                "printer-uri": self._printer_uri,
                "job-name": job_name,
                "copies": copies,
                "sides": sides,
                "media": media,
                "document-format": "application/pdf",
            },
            document=pdf_bytes,
        )
        job_ids = _values(resp.attributes, "job-id")
        if not job_ids or not isinstance(job_ids[0], int):
            raise IppError("Print-Job 响应中缺少 job-id，无法确认作业提交结果")
        return job_ids[0]

    def _request(
        self, op: int, attributes: dict[str, object], document: bytes = b""
    ) -> IppResponse:
        """发起一次 IPP 请求：HTTP POST、读全响应体并解码，非成功状态抛 IppError。"""
        self._request_id += 1
        packet = encode_operation(op, self._request_id, attributes) + document
        logger.debug(
            "发送 IPP 请求：op=0x%04X，request_id=%d，共 %d 字节", op, self._request_id, len(packet)
        )
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(
                "POST",
                self._path,
                body=packet,
                headers={
                    "Content-Type": "application/ipp",
                    "Content-Length": str(len(packet)),
                },
            )
            http_resp = conn.getresponse()
            body = http_resp.read()
        except TimeoutError as exc:
            raise IppTransportError(
                f"连接打印机 {self.host}:{self.port} 超时（超过 {self.timeout} 秒）"
            ) from exc
        except OSError as exc:
            raise IppTransportError(f"连接打印机 {self.host}:{self.port} 失败：{exc}") from exc
        except http.client.HTTPException as exc:
            raise IppTransportError(
                f"打印机 {self.host}:{self.port} 的 HTTP 响应非法：{exc}"
            ) from exc
        finally:
            conn.close()
        # 以下均已收到合法 HTTP 响应 → 打印机可达，属协议层失败，保持基类 IppError：
        # 真机测试只在 IppTransportError（不可达）时跳过，协议回归必须让测试失败
        if http_resp.status != 200:
            raise IppError(
                f"打印机 {self.host}:{self.port} 返回 HTTP {http_resp.status}，预期 200"
            )
        if not body:
            raise IppError(f"打印机 {self.host}:{self.port} 返回空响应体")
        try:
            resp = decode_response(body)
        except ValueError as exc:
            raise IppError(
                f"打印机 {self.host}:{self.port} 的 IPP 响应无法解码：{exc}"
            ) from exc
        if resp.status_code != 0:
            raise IppError(
                f"IPP 操作 0x{op:04X} 被打印机拒绝，状态码 0x{resp.status_code:04X}"
            )
        logger.debug("收到 IPP 响应：request_id=%d，status=0x%04X", resp.request_id, resp.status_code)
        return resp


def _values(attributes: dict[str, list[tuple[str, object]]], name: str) -> list[object]:
    """取某属性的全部值（含多值追加项），属性不存在时返回空列表。"""
    return [value for _name, value in attributes.get(name, [])]


def _string_values(attributes: dict[str, list[tuple[str, object]]], name: str) -> list[str]:
    """取某属性的全部字符串值，跳过 out-of-band 的 None。"""
    return [str(value) for value in _values(attributes, name) if value is not None]
