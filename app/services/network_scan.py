"""局域网 TCP 端口扫描：只用于确认哪些地址在监听 IPP 端口（631）。

实现刻意保持最小：asyncio + Semaphore 并发连接，超时即视为关闭；
扫描范围在上限内校验后才会真正展开，避免误配大网段时打爆句柄。
"""

from __future__ import annotations

import asyncio
import ipaddress
from typing import Any

MAX_SCAN_HOSTS = 1024


class ScanError(RuntimeError):
    """扫描配置非法（网段过大、端口越界等）。"""


async def scan_open_ips(
    network: ipaddress.IPv4Network,
    port: int,
    timeout: float,
    concurrency: int,
    *,
    connector: Any = None,
) -> list[str]:
    """并发连接 network 内每个地址的 port，返回连接成功的地址（字符串）。"""
    if not 1 <= port <= 65535:
        raise ScanError(f"端口非法：{port}")
    if concurrency < 1:
        raise ScanError(f"并发数非法：{concurrency}")
    # ponytail: /24 = 256 地址是这个家庭/小型办公场景的实际需要；
    # 上限只防误配 /8 这类把句柄和网卡打满；要扫更大网段就显式调高并评估耗时。
    if network.num_addresses > MAX_SCAN_HOSTS:
        raise ScanError(
            f"网段 {network} 包含 {network.num_addresses} 个地址，"
            f"超过单次扫描上限 {MAX_SCAN_HOSTS}"
        )
    if connector is None:
        connector = asyncio.open_connection

    hosts = list(network.hosts())
    semaphore = asyncio.Semaphore(concurrency)
    tasks = [
        asyncio.create_task(_probe(str(address), port, timeout, semaphore, connector))
        for address in hosts
    ]
    try:
        results = await asyncio.gather(*tasks, return_exceptions=True)
    except asyncio.CancelledError:
        for task in tasks:
            task.cancel()
        raise
    return [
        str(address)
        for address, result in zip(hosts, results)
        if result is True
    ]


async def _probe(
    ip: str,
    port: int,
    timeout: float,
    semaphore: asyncio.Semaphore,
    connector: Any,
) -> bool:
    async with semaphore:
        try:
            _reader, writer = await asyncio.wait_for(
                connector(ip, port), timeout=timeout
            )
        except (OSError, asyncio.TimeoutError):
            return False
        writer.close()
        wait_closed = getattr(writer, "wait_closed", None)
        if wait_closed is not None:
            # 服务器可能不响应 FIN，这里只做尽力而为，不阻塞扫描结果。
            try:
                await asyncio.wait_for(wait_closed(), 1.0)
            except (OSError, asyncio.TimeoutError):
                pass
        return True
