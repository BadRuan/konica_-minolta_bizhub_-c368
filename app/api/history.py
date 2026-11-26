# app/api/history.py
"""打印历史查询 API。"""

from fastapi import APIRouter, Query, Request

from app.repository.jobs import default_db_path, list_jobs

router = APIRouter()


def get_client_ip(request: Request) -> str:
    """取客户端 IP：带 X-Forwarded-For 时取第一个，否则直连地址。"""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


@router.get("/api/history")
def get_history(limit: int = Query(50, ge=1, le=500)) -> dict[str, object]:
    """按时间倒序返回最近 limit 条打印历史。"""
    return {"items": [item.model_dump() for item in list_jobs(default_db_path(), limit)]}
