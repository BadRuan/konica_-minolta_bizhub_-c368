"""最小 SNMPv2c 客户端：GET 单个 OID，只依赖标准库。

只实现发现打印机所需的一件事：读 MIB-II ifPhysAddress（.1.3.6.1.2.1.2.2.1.6.1）。
BER 编解码只覆盖 SNMPv2c 的 SEQUENCE / INTEGER / OCTET STRING / OID / NULL，
不解析整棵 MIB，也不处理 SNMPv3 —— 够用就好，超出范围的报文一律当作不可用。
"""

from __future__ import annotations

import asyncio
import secrets
import socket
from dataclasses import dataclass

IF_PHYS_ADDRESS_OID: tuple[int, ...] = (1, 3, 6, 1, 2, 1, 2, 2, 1, 6, 1)
SNMP_VERSION = 1  # SNMPv2c
SNMP_PORT = 161

_TAG_INTEGER = 0x02
_TAG_OCTET_STRING = 0x04
_TAG_NULL = 0x05
_TAG_OID = 0x06
_TAG_SEQUENCE = 0x30
_TAG_GET_RESPONSE = 0xA2


@dataclass(frozen=True)
class SnmpMessage:
    """GetRequest / GetResponse 的扁平化表示（本模块只关心顶层几个字段）。"""

    version: int
    community: str
    request_id: int
    oid: tuple[int, ...] | None = None
    value: bytes | None = None
    error_status: int = 0


# —— BER 编解码（仅本模块用到的子集）——


def _encode_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    payload = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(payload)]) + payload


def _encode_tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _encode_length(len(content)) + content


def _encode_integer(value: int) -> bytes:
    if value < 0:
        raise ValueError("只支持非负整数")
    payload = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    return _encode_tlv(_TAG_INTEGER, payload)


def _encode_oid(oid: tuple[int, ...]) -> bytes:
    if len(oid) < 2 or not 0 <= oid[0] <= 2 or oid[1] >= 40:
        raise ValueError(f"非法 OID：{oid}")
    payload = bytes([oid[0] * 40 + oid[1]])
    for node in oid[2:]:
        if node < 0:
            raise ValueError(f"非法 OID：{oid}")
        chunk = [node & 0x7F]
        node >>= 7
        while node:
            chunk.insert(0, 0x80 | (node & 0x7F))
            node >>= 7
        payload += bytes(chunk)
    return _encode_tlv(_TAG_OID, payload)


def encode_get_request(community: str, request_id: int) -> bytes:
    """编码 SNMPv2c GetRequest（无 varbind 值）。"""
    varbind = _encode_tlv(
        _TAG_SEQUENCE,
        _encode_oid(IF_PHYS_ADDRESS_OID) + _encode_tlv(_TAG_NULL, b""),
    )
    # GetRequest = 0xA0（和响应用同一套 varbind 结构）
    pdu = _encode_tlv(
        0xA0,
        _encode_integer(request_id)
        + _encode_integer(0)
        + _encode_integer(0)
        + _encode_tlv(_TAG_SEQUENCE, varbind),
    )
    return _encode_tlv(
        _TAG_SEQUENCE,
        _encode_integer(SNMP_VERSION)
        + _encode_tlv(_TAG_OCTET_STRING, community.encode())
        + pdu,
    )


def _read_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    if offset + 2 > len(data):
        raise ValueError("报文截断：缺少标签或长度")
    tag = data[offset]
    first_length = data[offset + 1]
    offset += 2
    if first_length & 0x80:
        count = first_length & 0x7F
        if count == 0 or offset + count > len(data):
            raise ValueError("报文截断：长度字节非法")
        length = int.from_bytes(data[offset:offset + count], "big")
        offset += count
    else:
        length = first_length
    end = offset + length
    if end > len(data):
        raise ValueError("报文截断：内容超出报文长度")
    return tag, data[offset:end], end


def _decode_integer(content: bytes) -> int:
    if not content:
        raise ValueError("INTEGER 内容为空")
    return int.from_bytes(content, "big")


def _decode_oid(content: bytes) -> tuple[int, ...]:
    if not content:
        raise ValueError("OID 内容为空")
    first = content[0]
    head = min(first // 40, 2)
    nodes = [head, first - head * 40]
    value = 0
    started = False
    for byte in content[1:]:
        value = (value << 7) | (byte & 0x7F)
        started = True
        if not byte & 0x80:
            nodes.append(value)
            value = 0
            started = False
    if started:
        raise ValueError("OID 编码截断")
    return tuple(nodes)


def parse_message(data: bytes) -> SnmpMessage:
    """解析 GetRequest / GetResponse（只取第一个 varbind）。"""
    tag, content, _ = _read_tlv(data, 0)
    if tag != _TAG_SEQUENCE:
        raise ValueError("不是 SNMP 报文：缺少顶层 SEQUENCE")
    tag, version_content, offset = _read_tlv(content, 0)
    if tag != _TAG_INTEGER:
        raise ValueError("报文缺少 version")
    version = _decode_integer(version_content)
    tag, community_content, offset = _read_tlv(content, offset)
    if tag != _TAG_OCTET_STRING:
        raise ValueError("报文缺少 community")
    community = community_content.decode("utf-8", errors="replace")
    tag, pdu, _ = _read_tlv(content, offset)
    if tag not in (0xA0, _TAG_GET_RESPONSE):
        raise ValueError("不支持的 SNMP PDU 类型")
    tag, request_id_content, pdu_offset = _read_tlv(pdu, 0)
    if tag != _TAG_INTEGER:
        raise ValueError("PDU 缺少 request-id")
    request_id = _decode_integer(request_id_content)
    tag, error_status_content, pdu_offset = _read_tlv(pdu, pdu_offset)
    if tag != _TAG_INTEGER:
        raise ValueError("PDU 缺少 error-status")
    error_status = _decode_integer(error_status_content)
    tag, _error_index, pdu_offset = _read_tlv(pdu, pdu_offset)
    if tag != _TAG_INTEGER:
        raise ValueError("PDU 缺少 error-index")
    tag, varbind_list, _ = _read_tlv(pdu, pdu_offset)
    if tag != _TAG_SEQUENCE or not varbind_list:
        raise ValueError("报文缺少 varbind")
    tag, varbind, _ = _read_tlv(varbind_list, 0)
    if tag != _TAG_SEQUENCE:
        raise ValueError("varbind 结构非法")
    tag, oid_content, varbind_offset = _read_tlv(varbind, 0)
    if tag != _TAG_OID:
        raise ValueError("varbind 缺少 OID")
    oid = _decode_oid(oid_content)
    tag, value_content, _ = _read_tlv(varbind, varbind_offset)
    value = None if tag == _TAG_NULL else value_content
    return SnmpMessage(
        version=version,
        community=community,
        request_id=request_id,
        oid=oid,
        value=value,
        error_status=error_status,
    )


def parse_phys_address(data: bytes) -> str | None:
    """从 GetResponse 中取出 6 字节 MAC，格式化为 00:20:6b:b6:78:54。"""
    try:
        message = parse_message(data)
    except ValueError:
        return None
    if (
        message.error_status != 0
        or message.oid != IF_PHYS_ADDRESS_OID
        or message.value is None
        or len(message.value) != 6
    ):
        return None
    return ":".join(f"{byte:02x}" for byte in message.value)


# —— 网络交换 ——


async def _udp_exchange(
    ip: str, payload: bytes, timeout: float, port: int = SNMP_PORT
) -> bytes:
    loop = asyncio.get_running_loop()
    future: asyncio.Future[bytes] = loop.create_future()

    def _on_response(response: bytes, _addr: tuple[str, int], _transport: object) -> None:
        if not future.done():
            future.set_result(response)

    transport, _protocol = await loop.create_datagram_endpoint(
        lambda: _DatagramProtocol(_on_response), remote_addr=(ip, port)
    )
    try:
        transport.sendto(payload)
        return await asyncio.wait_for(future, timeout)
    finally:
        transport.close()


class _DatagramProtocol(asyncio.DatagramProtocol):
    def __init__(self, on_response: object) -> None:
        self._on_response = on_response
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # 显式保存 transport：datagram_received 里直接用它，不依赖基类隐式赋值。
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._on_response(data, addr, self.transport)

    def error_received(self, exc: Exception) -> None:
        # 让等待超时接管：ICMP 不可达不会产生响应，超时后返回 None。
        return None


async def get_if_phys_address(
    ip: str, community: str, timeout: float
) -> str | None:
    """查询单个主机的第一个接口 MAC；任何异常/超时都返回 None。"""
    try:
        payload = encode_get_request(community, secrets.randbelow(2**31 - 1) + 1)
    except ValueError:
        return None
    try:
        response = await _udp_exchange(ip, payload, timeout)
    except (OSError, asyncio.TimeoutError, ValueError, socket.error):
        return None
    return parse_phys_address(response)
