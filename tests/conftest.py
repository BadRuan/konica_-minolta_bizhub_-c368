"""全局测试夹具：单测绝不触达真实局域网（captain R5 裁决）。

所有用例默认把发现服务的扫描/SNMP/IPP 名称查询替换为即时假实现；需要自己的
假实现时在用例内注入 PrinterDiscovery 的 scanner/mac_lookup/name_lookup。
同时每个用例重置发现单例，避免缓存与扫描状态在用例间串扰。
"""

import pytest

from app.services import discovery as discovery_module


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    """默认扫描器：网段内无任何开放端口，SNMP 无应答，IPP 名称无值。"""

    async def _fake_scan(network, port, timeout, concurrency):
        return []

    async def _fake_mac(ip, community, timeout):
        return None

    async def _fake_name(ip):
        return None

    monkeypatch.setattr(discovery_module, "_default_scan", _fake_scan)
    monkeypatch.setattr(discovery_module, "_default_mac_lookup", _fake_mac)
    monkeypatch.setattr(discovery_module, "_default_name_lookup", _fake_name)
    monkeypatch.setattr(discovery_module, "_discovery", None)
    yield
