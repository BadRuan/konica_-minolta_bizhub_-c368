# app/api/history.py
"""打印历史查询 API。"""

import ipaddress

from fastapi import APIRouter, Query, Request

from app.repository.jobs import default_db_path, job_stats, list_jobs

router = APIRouter()


def _usable_client_ip(value: str) -> str | None:
    """把一段转发头转成可落库的客户端 IP；非 IP / 网关 / 环回地址返回 None。"""
    try:
        addr = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    # 链路本地（含 pasta 网关 169.254.1.2）、环回、未指定、组播都不是客户端地址
    if addr.is_link_local or addr.is_loopback or addr.is_unspecified or addr.is_multicast:
        return None
    return str(addr)


def get_client_ip(request: Request) -> str:
    """取真实客户端 IP：X-Real-IP（nginx 可信设置）→ XFF 右起首个非可信跳 → 直连地址。

    XFF 最左值由客户端提供、可伪造；nginx 追加的 $remote_addr 在最右，故右起取值。
    """
    real_ip = request.headers.get("x-real-ip")
    if real_ip and (ip := _usable_client_ip(real_ip)):
        return ip

    forwarded = request.headers.get("x-forwarded-for", "")
    for hop in reversed(forwarded.split(",")):
        if hop.strip() and (ip := _usable_client_ip(hop)):
            return ip

    host = request.client.host if request.client else ""
    if not host:
        return ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host  # 非 IP 直连地址（如 TestClient）保持原样
    return _usable_client_ip(host) or ""


@router.get("/api/history")
def get_history(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    status: str | None = Query(None, pattern="^(pending|submitted|failed)$"),
    keyword: str | None = Query(None),
    date_from: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
) -> dict[str, object]:
    """按条件分页返回打印历史：items 为当前页（时间倒序），total 为过滤后总数。"""
    items, total = list_jobs(
        default_db_path(),
        limit=limit,
        offset=offset,
        status=status,
        keyword=keyword,
        date_from=date_from,
        date_to=date_to,
    )
    return {"items": [item.model_dump() for item in items], "total": total}


@router.get("/api/stats")
def get_stats() -> dict[str, object]:
    """运行统计：打印次数/用纸张数（仅统计已提交）与服务设备数（全部记录），since 为统计起始日常量。"""
    print_count, sheet_count, device_count = job_stats(default_db_path())
    return {
        "print_count": print_count,
        "sheet_count": sheet_count,
        "device_count": device_count,
        "since": "2026-11-26",
    }
