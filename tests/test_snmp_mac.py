"""SNMP 最小 BER 编解码单测：固定响应→MAC、错误/超时→None、请求编码往返。"""

import asyncio

from app.services.snmp_mac import (
    IF_PHYS_ADDRESS_OID,
    encode_get_request,
    get_if_phys_address,
    parse_message,
    parse_phys_address,
)

TARGET = "00:20:6b:b6:78:54"


def _tlv(tag: int, content: bytes) -> bytes:
    """最短长度编码的 BER TLV（测试侧独立构造，不复用实现）。"""
    return bytes([tag, len(content)]) + content


def _response(
    *,
    value: bytes = b"\x00\x20\x6b\xb6\x78\x54",
    oid: tuple[int, ...] = (1, 3, 6, 1, 2, 1, 2, 2, 1, 6, 1),
    error_status: int = 0,
    request_id: int = 1,
) -> bytes:
    """固定 GetResponse：version=1 / community=public / request-id / 一个 varbind。"""
    oid_content = bytes([40 * oid[0] + oid[1]]) + b"".join(bytes([arc]) for arc in oid[2:])
    varbind = _tlv(0x30, _tlv(0x06, oid_content) + _tlv(0x04, value))
    pdu = _tlv(
        0xA2,
        _tlv(0x02, bytes([request_id]))
        + _tlv(0x02, bytes([error_status]))
        + _tlv(0x02, b"\x00")
        + _tlv(0x30, varbind),
    )
    return _tlv(0x30, _tlv(0x02, b"\x01") + _tlv(0x04, b"public") + pdu)


def test_parse_fixed_response_returns_normalized_mac():
    assert parse_phys_address(_response()) == TARGET


def test_parse_error_status_returns_none():
    assert parse_phys_address(_response(error_status=2)) is None


def test_parse_wrong_oid_returns_none():
    assert parse_phys_address(_response(oid=(1, 3, 6, 1, 2, 1, 2, 2, 1, 6, 2))) is None


def test_parse_non_six_byte_value_returns_none():
    assert parse_phys_address(_response(value=b"\x00\x20")) is None


def test_parse_malformed_bytes_returns_none():
    assert parse_phys_address(b"\x30\x03\x02\x01\x01") is None


def test_encode_get_request_roundtrip():
    """请求编码可被自身解析器往返：version/community/request-id/OID 一致。"""
    message = parse_message(encode_get_request("public", 7))
    assert message.version == 1
    assert message.community == "public"
    assert message.request_id == 7
    assert message.oid == IF_PHYS_ADDRESS_OID
    assert message.value is None


def test_get_if_phys_address_returns_mac(monkeypatch):
    async def fake_exchange(ip: str, payload: bytes, timeout: float) -> bytes:
        return _response()

    monkeypatch.setattr("app.services.snmp_mac._udp_exchange", fake_exchange)
    assert asyncio.run(get_if_phys_address("10.0.0.9", "public", 0.5)) == TARGET


def test_get_if_phys_address_timeout_returns_none(monkeypatch):
    async def fake_exchange(ip: str, payload: bytes, timeout: float) -> bytes:
        raise asyncio.TimeoutError

    monkeypatch.setattr("app.services.snmp_mac._udp_exchange", fake_exchange)
    assert asyncio.run(get_if_phys_address("10.0.0.9", "public", 0.5)) is None


def test_get_if_phys_address_oserror_returns_none(monkeypatch):
    async def fake_exchange(ip: str, payload: bytes, timeout: float) -> bytes:
        raise OSError("network unreachable")

    monkeypatch.setattr("app.services.snmp_mac._udp_exchange", fake_exchange)
    assert asyncio.run(get_if_phys_address("10.0.0.9", "public", 0.5)) is None
