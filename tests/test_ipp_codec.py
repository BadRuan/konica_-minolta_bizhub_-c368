"""IPP 编解码器测试：请求/响应往返、状态码与多值属性解析。"""

import struct

from app.services.ipp_codec import decode_response, encode_operation


def test_roundtrip_get_attributes():
    data = encode_operation(0x000B, 1, {
        "attributes-charset": "utf-8",
        "attributes-natural-language": "zh-cn",
        "printer-uri": "ipp://192.168.10.86:631/printers/lp",
    })
    assert data[:2] == b"\x02\x00"
    resp = decode_response(data)   # 请求包结构与响应同构，可直接解
    assert resp.request_id == 1
    assert resp.attributes["attributes-charset"][0][1] == "utf-8"
    assert resp.attributes["printer-uri"][0][1] == "ipp://192.168.10.86:631/printers/lp"


def _attr(tag: int, name: bytes, value: bytes) -> bytes:
    """手工拼一个属性：value-tag + name-len(2B) + name + value-len(2B) + value。"""
    return bytes([tag]) + struct.pack(">H", len(name)) + name + struct.pack(">H", len(value)) + value


def test_decode_status_and_multi_value():
    # 构造：status=0, request_id=7, 属性 groups-supported 多值
    packet = (
        b"\x02\x00"                    # 版本 2.0
        + struct.pack(">H", 0x0000)    # status_code = 0
        + struct.pack(">I", 7)         # request_id = 7
        + b"\x01"                      # operation-attributes 组起始分隔 tag
        + _attr(0x44, b"groups-supported", b"print")
        + _attr(0x44, b"", b"pdf")     # name-len=0 表示同属性的追加值
        + b"\x03"                      # end-of-attributes
        + b"\x04" + _attr(0x44, b"should-not-appear", b"x")  # 0x03 之后的字节必须被忽略
    )
    resp = decode_response(packet)
    assert resp.status_code == 0
    assert resp.request_id == 7
    assert len(resp.attributes["groups-supported"]) >= 2
    assert [v for _, v in resp.attributes["groups-supported"]] == ["print", "pdf"]
    # 解码必须在 0x03 处停止，其后的组与属性不得出现
    assert "should-not-appear" not in resp.attributes


def _split_groups(data: bytes) -> list[tuple[int, list[str]]]:
    """把报文按分隔 tag 拆成 [(组标记, [组内属性名...]), ...]，解析到 0x03 为止。"""
    pos = 8
    groups: list[tuple[int, list[str]]] = []
    while data[pos] != 0x03:
        marker = data[pos]
        pos += 1
        names: list[str] = []
        while data[pos] >= 0x10:  # 值 tag 家族，直到下一个分隔/结束 tag
            pos += 1  # 跳过 value-tag
            name_len = int.from_bytes(data[pos:pos + 2], "big")
            pos += 2
            name = data[pos:pos + name_len]
            pos += name_len
            value_len = int.from_bytes(data[pos:pos + 2], "big")
            pos += 2
            pos += value_len
            if name_len:
                names.append(name.decode("utf-8"))
        groups.append((marker, names))
    return groups


def test_encode_splits_operation_and_job_groups():
    """严格校验的打印机要求 Job Template 属性（copies/media）在 0x02 组。"""
    data = encode_operation(0x0002, 9, {
        "attributes-charset": "utf-8",
        "attributes-natural-language": "zh-cn",
        "printer-uri": "ipp://192.168.10.86:631/printers/lp",
        "copies": 2,
        "media": "iso_a4_210x297mm",
    })
    groups = _split_groups(data)
    assert [marker for marker, _ in groups] == [0x01, 0x02]
    assert groups[0][1] == ["attributes-charset", "attributes-natural-language", "printer-uri"]
    assert groups[1][1] == ["copies", "media"]


def test_roundtrip_int_bool_list():
    data = encode_operation(0x0002, 5, {
        "copies": 2,
        "ipp-attribute-fidelity": True,
        "media": ["iso_a4_210x297mm", "na_letter_8.5x11in"],
    })
    resp = decode_response(data)
    assert resp.request_id == 5
    assert resp.attributes["copies"][0][1] == 2
    assert resp.attributes["ipp-attribute-fidelity"][0][1] is True
    assert [v for _, v in resp.attributes["media"]] == ["iso_a4_210x297mm", "na_letter_8.5x11in"]


def _first_value_tags(data: bytes) -> dict[str, int]:
    """遍历报文属性区，返回属性名 → 首值的 value-tag。"""
    tags: dict[str, int] = {}
    pos = 8
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == 0x03:
            break
        if tag < 0x10:
            continue
        name_len = int.from_bytes(data[pos:pos + 2], "big")
        pos += 2
        name = data[pos:pos + name_len]
        pos += name_len
        value_len = int.from_bytes(data[pos:pos + 2], "big")
        pos += 2
        pos += value_len
        if name_len:
            tags.setdefault(name.decode("utf-8"), tag)
    return tags


def test_string_value_tags_follow_rfc8011():
    """bizhub C368 严格校验 value-tag：job-name 须 name(0x42)、document-format 须
    mime-media-type(0x49)；误编 keyword(0x44) 会被真机拒绝（厂商私有状态码 0x0029）。"""
    data = encode_operation(0x0002, 7, {
        "attributes-charset": "utf-8",
        "attributes-natural-language": "zh-cn",
        "printer-uri": "ipp://192.168.10.86/ipp",
        "job-name": "测试作业",
        "document-format": "application/pdf",
    })
    tags = _first_value_tags(data)
    assert tags["job-name"] == 0x42
    assert tags["document-format"] == 0x49
    assert tags["printer-uri"] == 0x45
    assert tags["attributes-charset"] == 0x47
