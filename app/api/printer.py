# app/api/printer.py
"""打印机状态查询 API：IPP Get-Printer-Attributes（只读）。"""

import logging
from datetime import datetime

from fastapi import APIRouter

from app.config import settings
from app.services.ipp_client import IppClient, IppError, parse_status

logger = logging.getLogger(__name__)
router = APIRouter()


def _printer_name(attributes: dict[str, list[tuple[str, object]]]) -> str:
    """取 printer-name 属性；缺失时回退配置里的打印机名。"""
    values = attributes.get("printer-name")
    if values and isinstance(values[0][1], str) and values[0][1]:
        return values[0][1]
    return settings.printer_name


@router.get("/api/printer/status")
def printer_status() -> dict[str, object]:
    """查询打印机状态；IPP 不可达也返回 200，用 online/error 表达，前端好展示。"""
    try:
        attributes = IppClient(settings.printer_uri).get_attributes()
    except (IppError, OSError) as exc:
        logger.warning("打印机状态查询失败：%s", exc)
        return {"online": False, "error": str(exc)}

    status = parse_status(attributes)
    return {
        "name": _printer_name(attributes),
        "online": True,
        "state": status.state,
        "state_reasons": status.state_reasons,
        "media_supported": status.media_supported,
        "sides_supported": status.sides_supported,
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
