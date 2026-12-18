"""打印机状态接口：在线时返回能力，离线时自动重新发现并给出最后已知位置。"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter

from app.config import settings
from app.services.discovery import PrinterDiscovery, get_discovery
from app.services.ipp_client import IppClient, IppError, parse_status

router = APIRouter(tags=["printer"])
logger = logging.getLogger(__name__)


def _printer_name(attributes: dict[str, list[tuple[str, object]]]) -> str:
    values = attributes.get("printer-name")
    return str(values[0][1]) if values else settings.printer_name


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _identity(discovery: PrinterDiscovery | None) -> dict[str, object]:
    if discovery is None:
        return {"printer_ip": None, "printer_mac": None, "discovery": None}
    return {
        "printer_ip": discovery.printer_ip(),
        "printer_mac": discovery.printer_mac(),
        "discovery": discovery.summary(),
    }


def _offline(error: str, discovery: PrinterDiscovery | None) -> dict[str, object]:
    return {
        "online": False,
        "error": error,
        "checked_at": _now(),
        **_identity(discovery),
    }


def _refresh_discovery(discovery: PrinterDiscovery | None) -> None:
    if discovery is None:
        return
    try:
        discovery.refresh()
    except Exception as exc:      # noqa: BLE001 —— 发现失败只影响诊断字段
        logger.warning("离线状态触发打印机发现失败：%s", exc)


@router.get("/api/printer/status")
def printer_status() -> dict[str, object]:
    discovery = get_discovery()
    try:
        attributes = IppClient(discovery.ipp_uri()).get_attributes()
    except (IppError, OSError) as exc:
        _refresh_discovery(discovery)
        try:
            attributes = IppClient(discovery.ipp_uri()).get_attributes()
        except (IppError, OSError):
            return _offline(str(exc) or exc.__class__.__name__, discovery)
        except Exception as retry_exc:   # noqa: BLE001
            return _offline(str(retry_exc), discovery)
    status = parse_status(attributes)
    return {
        "name": _printer_name(attributes),
        "online": True,
        "state": status.state,
        "state_reasons": status.state_reasons,
        "media_supported": status.media_supported,
        "sides_supported": status.sides_supported,
        "checked_at": _now(),
        **_identity(discovery),
    }
