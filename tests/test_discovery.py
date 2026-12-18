"""发现服务单测：全 MAC 命中、后缀兜底/歧义、缓存、节流、并发合并、auto 网段。"""

import asyncio
import json
import threading

import pytest

from app.config import settings
from app.services.discovery import PrinterDiscovery, PrinterLocation, normalize_mac

TARGET = "00:20:6b:b6:78:54"


async def _no_mac(ip: str, community: str, timeout: float) -> str | None:
    return None


async def _no_name(ip: str) -> str | None:
    return None


def _service(
    monkeypatch,
    tmp_path,
    *,
    scan,
    mac=_no_mac,
    name=_no_name,
    clock=None,
    reachable=lambda ip: True,
) -> PrinterDiscovery:
    """构造隔离的发现服务：data_dir 指向 tmp、配置固定、默认时钟冻结。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "printer_scan_enabled", True)
    monkeypatch.setattr(settings, "printer_scan_subnet", "auto")
    monkeypatch.setattr(settings, "printer_scan_interval", 300)
    monkeypatch.setattr(settings, "printer_uri", "ipp://192.168.10.86:631")
    monkeypatch.setattr(settings, "lpr_host", "192.168.10.86")
    monkeypatch.setattr(settings, "printer_mac", TARGET)
    return PrinterDiscovery(
        scanner=scan,
        mac_lookup=mac,
        name_lookup=name,
        monotonic=clock or (lambda: 0.0),
        reachable=reachable,
    )


def _write_cache(tmp_path, ip: str, mac: str = TARGET, source: str = "snmp") -> None:
    (tmp_path / "printer_location.json").write_text(
        json.dumps({"ip": ip, "mac": mac, "source": source,
                    "discovered_at": "2026-12-18T12:00:00+08:00"}),
        encoding="utf-8",
    )


def test_normalize_mac_accepts_common_separators():
    assert normalize_mac("00-20-6B-B6-78-54") == TARGET
    assert normalize_mac("00206BB67854") == TARGET
    assert normalize_mac("00:20:6b:b6:78:54") == TARGET


def test_normalize_mac_rejects_invalid():
    assert normalize_mac("00:20:6b:b6:78") == ""
    assert normalize_mac("zz:20:6b:b6:78:54") == ""
    assert normalize_mac("") == ""


def test_full_mac_hit_uses_snmp_and_persists_cache(tmp_path, monkeypatch):
    seen = []

    async def scan(network, port, timeout, concurrency):
        seen.append(str(network))
        return ["10.0.0.5", "10.0.0.9"]

    async def mac(ip, community, timeout):
        return "00-20-6B-B6-78-54" if ip == "10.0.0.9" else None

    service = _service(monkeypatch, tmp_path, scan=scan, mac=mac)
    location = service.locate()
    assert location is not None
    assert location.ip == "10.0.0.9"
    assert location.mac == TARGET
    assert location.source == "snmp"
    assert seen == ["192.168.10.0/24"]
    cache = json.loads((tmp_path / "printer_location.json").read_text(encoding="utf-8"))
    assert cache["ip"] == "10.0.0.9"
    assert cache["mac"] == TARGET
    assert cache["source"] == "snmp"
    assert cache["discovered_at"]
    assert list(tmp_path.glob("*.tmp")) == []      # 原子替换后不留临时文件


def test_suffix_unique_hit_falls_back_to_ipp_dns_sd(tmp_path, monkeypatch):
    async def scan(network, port, timeout, concurrency):
        return ["10.0.0.5", "10.0.0.9"]

    async def name(ip):
        return {
            "10.0.0.5": "KONICAMINOLTA-bizhub-C368-B6-78-54",
            "10.0.0.9": "KONICAMINOLTA-bizhub-C368-3A-5B",
        }.get(ip)

    service = _service(monkeypatch, tmp_path, scan=scan, name=name)
    location = service.locate()
    assert location is not None
    assert location.ip == "10.0.0.5"
    assert location.source == "ipp-dns-sd"


def test_same_oui_prefix_with_different_suffix_is_not_target(tmp_path, monkeypatch):
    """诱饵 MAC 与目标同 OUI 前缀（00:20:6b）但后缀不同：只认目标 MAC，拒绝诱饵 IP。"""
    async def scan(network, port, timeout, concurrency):
        return ["10.0.0.5", "10.0.0.9"]

    async def mac(ip, community, timeout):
        if ip == "10.0.0.5":
            return "00:20:6b:aa:bb:cc"
        return TARGET

    service = _service(monkeypatch, tmp_path, scan=scan, mac=mac)
    location = service.locate()
    assert location is not None
    assert location.ip == "10.0.0.9"          # 只命中目标 MAC 所在 IP
    assert location.mac == TARGET
    assert location.source == "snmp"


def test_no_suffix_hit_keeps_previous_location(tmp_path, monkeypatch):
    """扫描到诱饵 MAC、名称后缀也不匹配：不得误命中，保留最后已知位置并标记失败。"""
    _write_cache(tmp_path, "10.0.0.2")

    async def scan(network, port, timeout, concurrency):
        return ["10.0.0.5"]

    async def mac(ip, community, timeout):
        return "00:20:6b:aa:bb:cc"

    async def name(ip):
        return "KONICAMINOLTA-bizhub-C368-3A-5B"

    service = _service(monkeypatch, tmp_path, scan=scan, mac=mac, name=name)
    location = service.locate()
    assert location is not None
    assert location.ip == "10.0.0.2"
    assert service.last_scan_ok is False
    assert "未找到" in (service.last_scan_error or "")


class _SnmpResponder(asyncio.DatagramProtocol):
    """本地 UDP 回环服务端：收到请求即按固定 GetResponse 应答。"""

    def __init__(self, response: bytes, received: list[bytes]) -> None:
        self._response = response
        self._received = received

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._received.append(data)
        self.transport.sendto(self._response, addr)  # type: ignore[attr-defined]


def _snmp_response(mac_value: bytes = b"\x00\x20\x6b\xb6\x78\x54") -> bytes:
    """测试侧独立构造的 SNMPv2c GetResponse（version=1/community=public/request-id=1）。"""
    def tlv(tag: int, content: bytes) -> bytes:
        return bytes([tag, len(content)]) + content

    oid = bytes([40 * 1 + 3, 6, 1, 2, 1, 2, 2, 1, 6, 1])
    varbind = tlv(0x30, tlv(0x06, oid) + tlv(0x04, mac_value))
    pdu = tlv(0xA2, tlv(0x02, b"\x01") + tlv(0x02, b"\x00") + tlv(0x02, b"\x00")
              + tlv(0x30, varbind))
    return tlv(0x30, tlv(0x02, b"\x01") + tlv(0x04, b"public") + pdu)


def test_snmp_udp_loopback_hits_real_datagram_protocol():
    """不经 monkeypatch：向本机 UDP 端口发请求，覆盖 _DatagramProtocol 的真实收包路径。"""
    from app.services.snmp_mac import _udp_exchange, encode_get_request, parse_phys_address

    async def run():
        received: list[bytes] = []
        loop = asyncio.get_running_loop()
        server, _protocol = await loop.create_datagram_endpoint(
            lambda: _SnmpResponder(_snmp_response(), received),
            local_addr=("127.0.0.1", 0),
        )
        try:
            port = server.get_extra_info("sockname")[1]
            payload = encode_get_request("public", 7)
            answer = await _udp_exchange("127.0.0.1", payload, 1.0, port=port)
        finally:
            server.close()
        assert received and received[0] == payload
        return parse_phys_address(answer)

    assert asyncio.run(run()) == TARGET


def test_suffix_ambiguity_is_rejected(tmp_path, monkeypatch):
    async def scan(network, port, timeout, concurrency):
        return ["10.0.0.1", "10.0.0.2"]

    async def name(ip):
        return "KONICAMINOLTA-bizhub-C368-B6-78-54"

    service = _service(monkeypatch, tmp_path, scan=scan, name=name)
    assert service.locate() is None
    assert service.last_scan_ok is False
    assert "歧义" in service.last_scan_error


def test_miss_keeps_previous_location(tmp_path, monkeypatch):
    _write_cache(tmp_path, "10.0.0.2")

    async def scan(network, port, timeout, concurrency):
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    location = service.locate()
    assert location is not None
    assert location.ip == "10.0.0.2"
    assert service.last_scan_ok is False
    assert service.last_scan_error
    cache = json.loads((tmp_path / "printer_location.json").read_text(encoding="utf-8"))
    assert cache["ip"] == "10.0.0.2"            # 未命中不丢旧位置


def test_cache_is_read_by_new_instance(tmp_path, monkeypatch):
    _write_cache(tmp_path, "10.0.0.7")

    async def scan(network, port, timeout, concurrency):
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    location = service.current()
    assert location is not None
    assert location.ip == "10.0.0.7"


def test_corrupt_cache_is_treated_as_empty(tmp_path, monkeypatch):
    (tmp_path / "printer_location.json").write_text("not-json", encoding="utf-8")

    async def scan(network, port, timeout, concurrency):
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    assert service.current() is None


def test_refresh_is_throttled_to_five_seconds(tmp_path, monkeypatch):
    calls = []
    now = [0.0]

    async def scan(network, port, timeout, concurrency):
        calls.append(1)
        return []

    service = _service(monkeypatch, tmp_path, scan=scan, clock=lambda: now[0])
    service.refresh()
    now[0] = 1.0
    service.refresh()
    assert len(calls) == 1
    now[0] = 5.5
    service.refresh()
    assert len(calls) == 2


def test_concurrent_refresh_merges_into_one_scan(tmp_path, monkeypatch):
    calls = []
    started = threading.Event()

    async def scan(network, port, timeout, concurrency):
        calls.append(1)
        started.set()
        await asyncio.sleep(0.1)
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    results = []

    def worker():
        results.append(service.refresh())

    first = threading.Thread(target=worker)
    first.start()
    assert started.wait(2)
    second = threading.Thread(target=worker)
    second.start()
    first.join()
    second.join()
    assert len(calls) == 1               # 并发请求合并为一次扫描
    assert len(results) == 2


def test_auto_subnet_derives_from_configured_uri(tmp_path, monkeypatch):
    seen = []

    async def scan(network, port, timeout, concurrency):
        seen.append(str(network))
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    service.locate()
    assert seen == ["192.168.10.0/24"]


def test_auto_subnet_prefers_cached_ip(tmp_path, monkeypatch):
    _write_cache(tmp_path, "10.1.2.3")
    seen = []

    async def scan(network, port, timeout, concurrency):
        seen.append(str(network))
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    service.locate()
    assert seen == ["10.1.2.0/24"]


def test_explicit_subnet_overrides_auto(tmp_path, monkeypatch):
    seen = []

    async def scan(network, port, timeout, concurrency):
        seen.append(str(network))
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    monkeypatch.setattr(settings, "printer_scan_subnet", "10.9.0.0/24")
    service.locate()
    assert seen == ["10.9.0.0/24"]


def test_subnet_over_1024_addresses_rejected_without_scan(tmp_path, monkeypatch):
    calls = []

    async def scan(network, port, timeout, concurrency):
        calls.append(1)
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    monkeypatch.setattr(settings, "printer_scan_subnet", "10.0.0.0/21")
    assert service.locate() is None
    assert calls == []
    assert "1024" in service.last_scan_error


def test_invalid_mac_disables_scan(tmp_path, monkeypatch):
    calls = []

    async def scan(network, port, timeout, concurrency):
        calls.append(1)
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    monkeypatch.setattr(settings, "printer_mac", "not-a-mac")
    assert service.locate() is None
    assert calls == []
    assert "MAC" in service.last_scan_error


def test_scan_disabled_uses_static_configuration(tmp_path, monkeypatch):
    calls = []

    async def scan(network, port, timeout, concurrency):
        calls.append(1)
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    monkeypatch.setattr(settings, "printer_scan_enabled", False)
    assert service.refresh() is None
    assert calls == []
    assert service.ipp_uri() == "ipp://192.168.10.86:631"
    assert service.lpr_host() == "192.168.10.86"


def test_ipp_uri_and_lpr_host_follow_discovered_location(tmp_path, monkeypatch):
    async def scan(network, port, timeout, concurrency):
        return ["10.0.0.9"]

    async def mac(ip, community, timeout):
        return TARGET

    service = _service(monkeypatch, tmp_path, scan=scan, mac=mac)
    assert service.locate() is not None
    assert service.ipp_uri() == "ipp://10.0.0.9:631"
    assert service.lpr_host() == "10.0.0.9"


def test_identity_falls_back_to_configuration_before_first_scan(tmp_path, monkeypatch):
    async def scan(network, port, timeout, concurrency):
        return []

    service = _service(monkeypatch, tmp_path, scan=scan)
    assert service.printer_ip() == "192.168.10.86"
    assert service.printer_mac() == TARGET
    assert service.summary() is None            # 首次成功发现前 discovery=null


def test_lifespan_starts_and_cancels_discovery_patrol(tmp_path, monkeypatch):
    import app.main as main_module

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    started, cancelled = [], []

    async def fake_patrol():
        started.append(True)
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(main_module, "_discovery_patrol", fake_patrol)

    async def run():
        async with main_module.lifespan(main_module.app):
            await asyncio.sleep(0)

    asyncio.run(run())
    assert started == [True]
    assert cancelled == [True]


def test_snmp_conflicting_mac_with_matching_name_suffix_is_rejected(tmp_path, monkeypatch):
    """SNMP 返回不同完整 MAC：即使 IPP 名称含目标后缀，也不得认定为目标。"""
    _write_cache(tmp_path, "10.0.0.2")

    async def scan(network, port, timeout, concurrency):
        return ["10.0.0.5"]

    async def mac(ip, community, timeout):
        return "00:20:6b:aa:bb:cc"

    async def name(ip):
        return "KONICAMINOLTA-bizhub-C368-B6-78-54"

    service = _service(monkeypatch, tmp_path, scan=scan, mac=mac, name=name)
    location = service.refresh()
    assert location is not None
    assert location.ip == "10.0.0.2"
    assert service.last_scan_ok is False


def test_needs_scan_true_when_last_success_is_stale(tmp_path, monkeypatch):
    now = [0.0]

    async def scan(network, port, timeout, concurrency):
        return ["10.0.0.9"]

    async def mac(ip, community, timeout):
        return TARGET

    service = _service(monkeypatch, tmp_path, scan=scan, mac=mac,
                       clock=lambda: now[0])
    assert service.refresh() is not None
    now[0] = 2 * settings.printer_scan_interval + 1
    assert service.needs_scan() is True


def test_needs_scan_false_when_healthy_and_fresh(tmp_path, monkeypatch):
    now = [0.0]

    async def scan(network, port, timeout, concurrency):
        return ["10.0.0.9"]

    async def mac(ip, community, timeout):
        return TARGET

    service = _service(monkeypatch, tmp_path, scan=scan, mac=mac,
                       clock=lambda: now[0], reachable=lambda ip: True)
    assert service.refresh() is not None
    now[0] = 1.0
    assert service.needs_scan() is False


def test_needs_scan_true_when_current_ip_is_unreachable(tmp_path, monkeypatch):
    now = [0.0]

    async def scan(network, port, timeout, concurrency):
        return ["10.0.0.9"]

    async def mac(ip, community, timeout):
        return TARGET

    service = _service(monkeypatch, tmp_path, scan=scan, mac=mac,
                       clock=lambda: now[0], reachable=lambda ip: False)
    assert service.refresh() is not None
    now[0] = 1.0
    assert service.needs_scan() is True
