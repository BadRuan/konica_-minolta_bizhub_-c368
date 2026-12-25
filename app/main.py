"""应用入口：DB 初始化、过期暂存清理、打印机发现巡检与 API 路由。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.history import router as history_router
from app.api.printer import router as printer_router
from app.api.prints import router as prints_router
from app.api.uploads import router as uploads_router
from app.config import settings
from app.models import BusinessError
from app.repository.jobs import default_db_path, init_db
from app.services.cleanup import CHECK_INTERVAL_SECONDS, cleanup_stale_uploads
from app.services.discovery import get_discovery

if TYPE_CHECKING:
    from app.services.discovery import PrinterDiscovery

logger = logging.getLogger(__name__)


def _configure_app_logging() -> None:
    """给应用自身命名空间（app.*）配 INFO 级 stderr 输出。

    根 logger 默认 WARNING 且 Uvicorn 只配 uvicorn.*，导致应用 INFO 日志被整体丢弃；
    此处只接管 app 命名空间并关闭 propagate，避免与根配置重复输出。
    """
    app_logger = logging.getLogger("app")
    if not app_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )
        app_logger.addHandler(handler)
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = False


_configure_app_logging()

INITIAL_SCAN_BACKOFF_SECONDS = (10.0, 30.0, 60.0)
MIN_SCAN_INTERVAL_SECONDS = 60.0


async def _periodic_cleanup() -> None:
    """每 24 小时清理一次超期暂存文件。"""
    while True:
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
        cleanup_stale_uploads(settings.data_dir / "uploads")


async def _discovery_patrol() -> None:
    """启动时退避扫描一次，之后按 PRINTER_SCAN_INTERVAL 巡检 IP 漂移。"""
    if not settings.printer_scan_enabled:
        return
    discovery = get_discovery()
    discovery.load_cache()
    for delay in INITIAL_SCAN_BACKOFF_SECONDS:
        await asyncio.sleep(delay)
        location = await asyncio.to_thread(discovery.refresh)
        if location is not None:
            logger.info("打印机发现成功：%s（来源 %s）", location.ip, location.source)
            return await _patrol_forever(discovery)
    logger.warning("三次启动扫描均未找到目标打印机，转入周期巡检")
    await _patrol_forever(discovery)


async def _patrol_forever(discovery: PrinterDiscovery) -> None:
    interval = max(MIN_SCAN_INTERVAL_SECONDS, float(settings.printer_scan_interval))
    while True:
        await asyncio.sleep(interval)
        # 当前 IP 不可达或距上次成功发现超过 2 个 interval 时重新定位；
        # 探活会阻塞，放到线程里避免占住事件循环。
        if await asyncio.to_thread(discovery.needs_scan):
            location = await asyncio.to_thread(discovery.refresh)
            if location is not None:
                logger.info("打印机位置已更新：%s", location.ip)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时建历史库表并清理超期暂存（均幂等），后台周期清理与发现巡检。"""
    init_db(default_db_path())
    cleanup_stale_uploads(settings.data_dir / "uploads")
    cleanup_task = asyncio.create_task(_periodic_cleanup())
    discovery_task = asyncio.create_task(_discovery_patrol())
    yield
    for task in (cleanup_task, discovery_task):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="LAN Print Service", lifespan=lifespan)


app.include_router(history_router)
app.include_router(uploads_router)
app.include_router(prints_router)
app.include_router(printer_router)


@app.exception_handler(BusinessError)
async def business_error_handler(_request: Request, exc: BusinessError) -> JSONResponse:
    """业务异常统一转 400 {"detail": ...}。"""
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/api/health")
async def health() -> dict[str, str]:
    """健康检查。"""
    return {"status": "ok"}
