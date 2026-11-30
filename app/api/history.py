# app/api/history.py
"""打印历史查询 API。"""

from fastapi import APIRouter, Query, Request

from app.repository.jobs import default_db_path, job_stats, list_jobs

router = APIRouter()


def get_client_ip(request: Request) -> str:
    """取客户端 IP：带 X-Forwarded-For 时取第一个，否则直连地址。"""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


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
