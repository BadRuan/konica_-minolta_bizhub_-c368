"""按 MAC 锁定打印机的发现服务。

职责：扫描局域网 IPP 端口 → SNMP 读 MAC（失败再取 IPP DNS-SD 名称后缀）
→ 命中即缓存位置；未命中保留旧位置。所有网络能力都可注入，便于单测不碰真网络。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app.config import settings
from app.services import snmp_mac
from app.services.ipp_client import IppClient, IppError, parse_ipp_uri
from app.services.network_scan import MAX_SCAN_HOSTS, ScanError, scan_open_ips

logger = logging.getLogger(__name__)

CACHE_FILE = "printer_location.json"
REFRESH_INTERVAL_SECONDS = 5.0
SUFFIX_LENGTH = 3      # MAC 末 3 字节 = 6 位十六进制
SOURCE_SNMP = "snmp"
SOURCE_DNS_SD = "ipp-dns-sd"


def normalize_mac(value: str) -> str:
    """规范化 MAC 为 00:20:6b:b6:78:54；非法返回空串。"""
    cleaned = re.sub(r"[:\-.\s]", "", value or "").lower()
    if len(cleaned) != 12 or any(ch not in "0123456789abcdef" for ch in cleaned):
        return ""
    return ":".join(cleaned[index:index + 2] for index in range(0, 12, 2))


def mac_suffix(mac: str) -> str:
    """取 MAC 末 3 字节的 6 位十六进制（B6-78-54 形式比较用）。"""
    return normalize_mac(mac).replace(":", "")[-SUFFIX_LENGTH * 2:]


@dataclass(frozen=True)
class PrinterLocation:
    """命中后的打印机位置；last_scan_* 记录最近一次扫描的真实结果。"""

    ip: str
    mac: str
    source: str
    discovered_at: str
    last_scan_at: str | None = None
    last_scan_ok: bool = False
    last_scan_error: str | None = None


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _default_reachable(ip: str) -> bool:
    """快速探活当前 IP 的 IPP 端口，用于判断“健康但已漂移”是否需要重扫。"""
    try:
        socket.create_connection((ip, settings.printer_scan_port), timeout=0.3).close()
    except OSError:
        return False
    return True


class PrinterDiscovery:
    """发现门面：同步，可注入 scanner / mac / name 以便测试。"""

    def __init__(
        self,
        *,
        scanner: Callable[[Any, int, float, int], Any] | None = None,
        mac_lookup: Callable[[str, str, float], Any] | None = None,
        name_lookup: Callable[[str], Any] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        reachable: Callable[[str], bool] | None = None,
    ) -> None:
        self._scanner = scanner or _default_scan
        self._mac_lookup = mac_lookup or _default_mac_lookup
        self._name_lookup = name_lookup or _default_name_lookup
        self._monotonic = monotonic
        self._reachable = reachable or _default_reachable
        self._lock = threading.Lock()
        self._scanning = False
        self._scan_done = threading.Event()
        self._last_refresh_at: float | None = None
        self._last_success_at: float | None = None
        self._last_scan_at: str | None = None
        self._last_scan_ok = False
        self._last_scan_error: str | None = None
        self._location: PrinterLocation | None = None
        self._cache_loaded = False

    # —— 公开状态 ——

    @property
    def last_scan_ok(self) -> bool:
        return self._last_scan_ok

    @property
    def last_scan_error(self) -> str | None:
        return self._last_scan_error

    def current(self) -> PrinterLocation | None:
        """读缓存（不触发扫描）；缓存坏掉按无缓存处理。"""
        if not self._cache_loaded:
            self._location = self.load_cache()
            self._cache_loaded = True
        return self._location

    def load_cache(self) -> PrinterLocation | None:
        path = _cache_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not data.get("ip"):
            return None
        mac = normalize_mac(str(data.get("mac", ""))) or str(data.get("mac", ""))
        return PrinterLocation(
            ip=str(data["ip"]),
            mac=mac,
            source=str(data.get("source", "")),
            discovered_at=str(data.get("discovered_at", "")),
        )

    # —— 扫描与刷新 ——

    def needs_scan(self) -> bool:
        if not settings.printer_scan_enabled:
            return False
        if not normalize_mac(settings.printer_mac):
            return False
        location = self.current()
        if location is None or not self._last_scan_ok:
            return True
        interval = max(60.0, float(settings.printer_scan_interval))
        if self._last_success_at is not None and self._monotonic() - self._last_success_at > 2 * interval:
            return True
        return not self._reachable(location.ip)

    def refresh(self) -> PrinterLocation | None:
        """强制扫描（5s 内复用结果，并发请求合并到一次扫描）。"""
        with self._lock:
            if self._scanning:
                done: threading.Event | None = self._scan_done
            else:
                done = None
                if self._can_reuse():
                    return self._location
                self._scanning = True
                self._scan_done.clear()
                self._last_refresh_at = self._monotonic()
        if done is not None:
            done.wait()
            return self._location
        try:
            return self.locate()
        finally:
            with self._lock:
                self._scanning = False
                self._scan_done.set()

    def locate(self) -> PrinterLocation | None:
        """扫描一次并把结果落到缓存；未命中/失败保留最后已知位置。"""
        self._last_refresh_at = self._monotonic()
        if not settings.printer_scan_enabled:
            return None
        self._last_scan_at = _now_iso()
        try:
            found = self._scan_for_printer()
        except Exception as exc:      # noqa: BLE001 —— 发现失败不能拖垮打印主流程
            return self._record_failure(str(exc) or exc.__class__.__name__)
        if found is not None:
            self._persist(found)
            self._last_scan_ok = True
            self._last_scan_error = None
            self._last_success_at = self._monotonic()
            self._location = replace(
                found,
                last_scan_at=self._last_scan_at,
                last_scan_ok=True,
                last_scan_error=None,
            )
            return self._location
        return self._record_failure("扫描完成，但未找到匹配 MAC 的打印机")

    def _record_failure(self, error: str) -> PrinterLocation | None:
        logger.warning("打印机发现失败：%s", error)
        self._last_scan_ok = False
        self._last_scan_error = error
        old = self.current()
        if old is None:
            return None
        self._location = replace(
            old,
            last_scan_at=self._last_scan_at,
            last_scan_ok=False,
            last_scan_error=error,
        )
        return self._location

    def _can_reuse(self) -> bool:
        return (
            self._last_refresh_at is not None
            and self._monotonic() - self._last_refresh_at < REFRESH_INTERVAL_SECONDS
        )

    def _scan_for_printer(self) -> PrinterLocation | None:
        mac = normalize_mac(settings.printer_mac)
        if not mac:
            raise ValueError("PRINTER_MAC 未配置或格式非法")
        network = _scan_network(self.current())
        if network.num_addresses > MAX_SCAN_HOSTS:
            raise ScanError(
                f"网段 {network} 包含 {network.num_addresses} 个地址，"
                f"超过单次扫描上限 {MAX_SCAN_HOSTS}"
            )
        ips = self._run(self._scanner(network, settings.printer_scan_port,
                                      settings.printer_scan_timeout,
                                      settings.printer_scan_concurrency))
        return self._match(ips, mac)

    def _match(self, ips: list[str], mac: str) -> PrinterLocation | None:
        community = settings.printer_snmp_community
        timeout = settings.printer_snmp_timeout
        candidates: list[tuple[str, str]] = []
        for ip in ips:
            found = self._run(self._mac_lookup(ip, community, timeout))
            normalized = normalize_mac(found or "")
            if found:
                if normalized == mac:
                    return PrinterLocation(ip=ip, mac=mac, source=SOURCE_SNMP,
                                           discovered_at=_now_iso())
                # SNMP 已返回不同 MAC：判定不是目标，不再用名称后缀兜底
                logger.debug("%s 的 MAC %s 与目标不符，跳过", ip, found)
                continue
            name = self._run(self._name_lookup(ip))
            if name and mac_suffix(mac).upper() in _name_compact(name):
                candidates.append((ip, name))
        if len(candidates) == 1:
            return PrinterLocation(ip=candidates[0][0], mac=mac,
                                   source=SOURCE_DNS_SD, discovered_at=_now_iso())
        if len(candidates) > 1:
            raise ValueError(
                "DNS-SD 名称后缀存在歧义，拒绝自动认定："
                + "；".join(f"{ip} {name}" for ip, name in candidates)
            )
        return None

    def _persist(self, location: PrinterLocation) -> None:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(asdict(location), ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, path)

    # —— 供 IPP / LPR 使用的生效地址 ——

    def ipp_uri(self) -> str:
        location = self.current()
        if location is not None:
            return f"ipp://{location.ip}:631"
        return settings.printer_uri

    def lpr_host(self) -> str:
        location = self.current()
        return location.ip if location is not None else settings.lpr_host

    def printer_ip(self) -> str:
        location = self.current()
        if location is not None:
            return location.ip
        try:
            return parse_ipp_uri(settings.printer_uri)[0]
        except (IppError, ValueError, IndexError):
            return settings.lpr_host

    def printer_mac(self) -> str:
        return normalize_mac(settings.printer_mac) or settings.printer_mac

    def summary(self) -> dict[str, object] | None:
        location = self.current()
        if location is None:
            return None
        return {
            "ip": location.ip,
            "mac": location.mac,
            "source": location.source,
            "discovered_at": location.discovered_at,
            "last_scan_at": location.last_scan_at,
            "last_scan_ok": location.last_scan_ok,
            "last_scan_error": location.last_scan_error,
        }

    def _run(self, awaitable: Any) -> Any:
        """把协程丢给专用事件循环线程同步执行（API 层保持同步 def）。"""
        if not asyncio.iscoroutine(awaitable):
            return awaitable
        return asyncio.run_coroutine_threadsafe(awaitable, _shared_loop()).result()


def _name_compact(name: str) -> str:
    """去掉 IPP printer-dns-sd-name 里的分隔符并大写，便于和 MAC 末段比较。"""
    return re.sub(r"[^0-9A-Za-z]", "", name).upper()


def _scan_network(cached: PrinterLocation | None) -> ipaddress.IPv4Network:
    """解析扫描网段：auto = 缓存 IP → PRINTER_URI → LPR_HOST 所在 /24。"""
    configured = (settings.printer_scan_subnet or "").strip()
    if configured and configured.lower() != "auto":
        try:
            return ipaddress.ip_network(configured, strict=False)
        except ValueError as exc:
            raise ValueError(f"PRINTER_SCAN_SUBNET 非法：{configured}") from exc
    for candidate in (
        cached.ip if cached else None,
        _ipp_host(),
        settings.lpr_host,
    ):
        if not candidate:
            continue
        try:
            return ipaddress.ip_network(f"{candidate}/24", strict=False)
        except ValueError:
            continue
    raise ValueError("无法推导扫描网段，请显式配置 PRINTER_SCAN_SUBNET")


def _ipp_host() -> str | None:
    try:
        return parse_ipp_uri(settings.printer_uri)[0]
    except (IppError, ValueError, IndexError):
        return None


def _cache_path() -> Path:
    return Path(settings.data_dir) / CACHE_FILE


# —— 默认实现（生产环境才真正访问网络）——


async def _default_scan(
    network: ipaddress.IPv4Network, port: int, timeout: float, concurrency: int
) -> list[str]:
    return await scan_open_ips(network, port, timeout, concurrency)


async def _default_mac_lookup(ip: str, community: str, timeout: float) -> str | None:
    return await snmp_mac.get_if_phys_address(ip, community, timeout)


async def _default_name_lookup(ip: str) -> str | None:
    client = IppClient(f"ipp://{ip}:631")
    try:
        attributes = await asyncio.to_thread(client.get_attributes)
    except (IppError, OSError):
        return None
    values = attributes.get("printer-dns-sd-name")
    return str(values[0][1]) if values else None


_shared: asyncio.AbstractEventLoop | None = None
_shared_lock = threading.Lock()


def _shared_loop() -> asyncio.AbstractEventLoop:
    """常驻事件循环线程：避免每个请求线程各自 asyncio.run 新建/销毁循环。"""
    global _shared
    with _shared_lock:
        if _shared is None or _shared.is_closed():
            loop = asyncio.new_event_loop()
            threading.Thread(target=_serve_loop, args=(loop,), daemon=True).start()
            _shared = loop
        return _shared


def _serve_loop(loop: asyncio.AbstractEventLoop) -> None:
    asyncio.set_event_loop(loop)
    loop.run_forever()


_discovery: PrinterDiscovery | None = None


def get_discovery() -> PrinterDiscovery:
    global _discovery
    if _discovery is None:
        _discovery = PrinterDiscovery()
    return _discovery
