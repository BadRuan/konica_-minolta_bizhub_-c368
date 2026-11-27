"""IPP 二进制报文编解码（RFC 8010），仅依赖标准库 struct。

请求包 = 版本(2B) + 操作/状态(2B) + request-id(4B) + 属性组 + 0x03；
属性   = value-tag(1B) + name-len(2B) + name + value-len(2B) + value。
"""

import logging
import struct
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# ---- 分隔 tag（0x00–0x0F 家族：单字节，无负载）----
TAG_OPERATION_ATTRIBUTES = 0x01
TAG_JOB_ATTRIBUTES = 0x02
TAG_END_ATTRIBUTES = 0x03
TAG_PRINTER_ATTRIBUTES = 0x04
TAG_UNSUPPORTED_ATTRIBUTES = 0x05

# ---- 值 tag（≥0x10 家族：name/value 均带 2 字节长度前缀）----
TAG_UNSUPPORTED_VALUE = 0x10
TAG_DEFAULT_VALUE = 0x11
TAG_UNKNOWN_VALUE = 0x12
TAG_NO_VALUE = 0x13
TAG_INTEGER = 0x21
TAG_BOOLEAN = 0x22
TAG_ENUM = 0x23
TAG_OCTET_STRING = 0x30
TAG_DATE_TIME = 0x31
TAG_RESOLUTION = 0x32
TAG_RANGE_OF_INTEGER = 0x33
TAG_TEXT_WITH_LANGUAGE = 0x35
TAG_NAME_WITH_LANGUAGE = 0x36
TAG_TEXT = 0x41
TAG_NAME = 0x42
TAG_KEYWORD = 0x44
TAG_URI = 0x45
TAG_URI_SCHEME = 0x46
TAG_CHARSET = 0x47
TAG_NATURAL_LANGUAGE = 0x48
TAG_MIME_MEDIA_TYPE = 0x49
TAG_MEMBER_ATTR_NAME = 0x4A

# 字符串类属性按属性名映射 value-tag，其余字符串默认按 keyword 编码。
# job-name/document-format 必须用 RFC 8011 的 name/mime-media-type：
# 编成 keyword(0x44) 会被 bizhub C368 以厂商私有状态码 0x0029 拒收（实测）。
_STRING_TAGS = {
    "attributes-charset": TAG_CHARSET,
    "attributes-natural-language": TAG_NATURAL_LANGUAGE,
    "printer-uri": TAG_URI,
    "job-name": TAG_NAME,
    "document-format": TAG_MIME_MEDIA_TYPE,
    "requesting-user-name": TAG_NAME,
}


@dataclass
class IppResponse:
    """解码后的 IPP 响应。

    attributes：属性名 → [(本次值的名称, 值), ...]；
    追加值（name-len=0）的名称为空串。
    """

    status_code: int
    request_id: int
    attributes: dict[str, list[tuple[str, object]]] = field(default_factory=dict)


# Job Template 属性（RFC 8011 表 2）：必须编入 0x02 job-attributes 组，
# 严格校验的打印机（如 bizhub C368）会拒绝把它们放在 operation 组里。
_JOB_TEMPLATE_ATTRS = frozenset({
    "copies",
    "media",
    "media-type",
    "media-source",
    "sides",
    "finishings",
    "number-up",
    "orientation-requested",
    "print-color-mode",
    "print-quality",
    "print-scaling",
    "output-bin",
    "printer-resolution",
})


def encode_operation(op: int, request_id: int, attributes: dict[str, object]) -> bytes:
    """把操作与属性打包为 IPP 请求报文（版本 2.0）。

    属性按 RFC 8010 分组：Job Template 属性（见 _JOB_TEMPLATE_ATTRS）进
    0x02 job-attributes 组，其余（charset/uri 等）进 0x01 operation 组；
    组顺序保持 0x01 在前、0x02 在后，末尾 0x03。无 Job Template 属性时不发空 0x02 组。
    attributes 的值支持 str / int / bool / list（list 逐值编码为多值属性）。
    """
    out = bytearray(struct.pack(">BBHI", 2, 0, op, request_id))
    out.append(TAG_OPERATION_ATTRIBUTES)
    for name, value in attributes.items():
        if name not in _JOB_TEMPLATE_ATTRS:
            _encode_attribute(out, name, value)
    job_items = [(name, value) for name, value in attributes.items() if name in _JOB_TEMPLATE_ATTRS]
    if job_items:
        out.append(TAG_JOB_ATTRIBUTES)
        for name, value in job_items:
            _encode_attribute(out, name, value)
    out.append(TAG_END_ATTRIBUTES)
    return bytes(out)


def decode_response(data: bytes) -> IppResponse:
    """解码 IPP 响应（请求包结构同构，亦可解码）。

    遇到 end-of-attributes（0x03）即停止，其后字节（可选数据）不再解析；
    未知值 tag 按“2 字节长度前缀”家族通用跳过。
    """
    if len(data) < 8:
        raise ValueError(f"IPP 报文过短：{len(data)} 字节，不足 8 字节头部")
    _version_major, _version_minor, status_code, request_id = struct.unpack(">BBHI", data[:8])
    attributes: dict[str, list[tuple[str, object]]] = {}
    current_name: str | None = None
    pos = 8
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == TAG_END_ATTRIBUTES:
            break  # 0x03 之后是可选数据，解码到此为止
        if tag < 0x10:
            # 分隔 tag（各属性组起始）：单字节无负载，新组开始后旧属性名失效
            current_name = None
            continue
        name_len, pos = _read_u16(data, pos)
        name_raw, pos = _read_bytes(data, pos, name_len)
        name = name_raw.decode("utf-8", errors="replace")
        if name_len > 0:
            current_name = name
        value_len, pos = _read_u16(data, pos)
        raw, pos = _read_bytes(data, pos, value_len)
        value = _decode_value(tag, raw)
        if current_name is None:
            logger.warning("跳过没有属性名的值：tag=0x%02x，长度=%d", tag, value_len)
            continue
        attributes.setdefault(current_name, []).append((name if name_len else "", value))
    return IppResponse(status_code=status_code, request_id=request_id, attributes=attributes)


def _encode_attribute(out: bytearray, name: str, value: object) -> None:
    """编码单个属性；list 值按“首值带名 + 追加值 name-len=0”展开。"""
    name_bytes = name.encode("utf-8")
    if isinstance(value, list):
        if not value:
            logger.warning("属性 %s 的列表值为空，已跳过", name)
            return
        for index, item in enumerate(value):
            tag = _tag_for(name, item)
            _write_value(out, tag, name_bytes if index == 0 else b"", item)
        return
    _write_value(out, _tag_for(name, value), name_bytes, value)


def _tag_for(name: str, value: object) -> int:
    """按值类型（必要时结合属性名）选择 value-tag。"""
    if isinstance(value, bool):  # bool 是 int 的子类，必须先判断
        return TAG_BOOLEAN
    if isinstance(value, int):
        return TAG_INTEGER
    if isinstance(value, str):
        return _STRING_TAGS.get(name, TAG_KEYWORD)
    raise TypeError(f"属性 {name} 的值类型 {type(value).__name__} 不支持编码")


def _write_value(out: bytearray, tag: int, name_bytes: bytes, value: object) -> None:
    """写入一个属性/追加值：value-tag + name-len + name + value-len + value。"""
    if tag == TAG_BOOLEAN:
        raw = b"\x01" if value else b"\x00"
    elif tag == TAG_INTEGER:
        raw = struct.pack(">i", value)  # type: ignore[arg-type]
    else:
        raw = value.encode("utf-8")  # type: ignore[union-attr]
    out += bytes([tag])
    out += struct.pack(">H", len(name_bytes))
    out += name_bytes
    out += struct.pack(">H", len(raw))
    out += raw


def _decode_value(tag: int, raw: bytes) -> object:
    """按 value-tag 家族把原始字节解成 Python 值。"""
    if 0x10 <= tag <= 0x17:
        # out-of-band（unsupported/default/unknown/no-value 等）：语义为“无值”
        return None
    if tag in (TAG_INTEGER, TAG_ENUM):
        if len(raw) != 4:
            logger.warning("整数类 tag=0x%02x 长度异常：%d 字节，按原始字节返回", tag, len(raw))
            return raw
        return struct.unpack(">i", raw)[0]
    if tag == TAG_BOOLEAN:
        if len(raw) != 1:
            logger.warning("布尔类 tag=0x%02x 长度异常：%d 字节，按原始字节返回", tag, len(raw))
            return raw
        return raw[0] != 0
    if tag in (TAG_OCTET_STRING, TAG_DATE_TIME, TAG_RESOLUTION, TAG_RANGE_OF_INTEGER):
        # 二进制/结构化值：保持原始字节，交上层按需解析
        return raw
    # 字符串类（含未知 tag）：UTF-8 解码，非法字节替换，不抛异常
    return raw.decode("utf-8", errors="replace")


def _read_bytes(data: bytes, pos: int, size: int) -> tuple[bytes, int]:
    """从 pos 读取 size 字节；越界说明报文损坏。"""
    if pos + size > len(data):
        raise ValueError(
            f"IPP 报文损坏：偏移 {pos} 处还需 {size} 字节，仅剩 {len(data) - pos} 字节"
        )
    return data[pos:pos + size], pos + size


def _read_u16(data: bytes, pos: int) -> tuple[int, int]:
    """从 pos 读取 2 字节大端无符号长度。"""
    raw, pos = _read_bytes(data, pos, 2)
    return struct.unpack(">H", raw)[0], pos
