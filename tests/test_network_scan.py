"""TCP 扫描单测：open 集合、超时、并发上限、地址数上限（纯 asyncio，不触网）。"""

import asyncio
import ipaddress

import pytest

from app.services.network_scan import ScanError, scan_open_ips


class _Writer:
    """假 StreamWriter：只实现扫描收尾要用的两个方法。"""

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass


def _run(coro):
    return asyncio.run(coro)


def test_scan_returns_open_ips_only():
    """假连接函数：仅 10.0.0.1 / 10.0.0.3 连接成功，其余报 OSError。"""

    async def fake_connector(host: str, port: int):
        if host in {"10.0.0.1", "10.0.0.3"}:
            return object(), _Writer()
        raise OSError("connection refused")

    result = _run(
        scan_open_ips(
            ipaddress.ip_network("10.0.0.0/29"), 631, 0.1, 4, connector=fake_connector
        )
    )
    assert result == ["10.0.0.1", "10.0.0.3"]


def test_scan_timeout_is_treated_as_closed():
    """连接超过单 IP 超时仍未建立 → 该地址不计入 open 集合。"""

    async def slow_connector(host: str, port: int):
        await asyncio.sleep(0.2)
        return object(), _Writer()

    result = _run(
        scan_open_ips(
            ipaddress.ip_network("10.0.0.0/29"), 631, 0.01, 4, connector=slow_connector
        )
    )
    assert result == []


def test_scan_respects_concurrency_cap():
    """并发探测数不超过 concurrency 上限。"""
    state = {"active": 0, "peak": 0}

    async def counting_connector(host: str, port: int):
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        try:
            await asyncio.sleep(0.01)
            return object(), _Writer()
        finally:
            state["active"] -= 1

    result = _run(
        scan_open_ips(
            ipaddress.ip_network("10.0.0.0/28"), 631, 1.0, 4, connector=counting_connector
        )
    )
    assert len(result) == 14          # /28 去掉网络/广播地址
    assert state["peak"] <= 4
    assert state["peak"] > 1


def test_scan_rejects_networks_over_1024_addresses():
    """地址数上限 1024：/21（2046 个地址）直接拒绝，不发起探测。"""
    with pytest.raises(ScanError) as exc:
        _run(
            scan_open_ips(
                ipaddress.ip_network("10.0.0.0/21"), 631, 0.1, 8,
                connector=lambda host, port: None,
            )
        )
    assert "1024" in str(exc.value)
