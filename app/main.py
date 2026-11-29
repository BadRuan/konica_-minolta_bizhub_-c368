# app/main.py
import asyncio
from contextlib import asynccontextmanager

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


async def _periodic_cleanup() -> None:
    """每 24 小时清理一次超期暂存文件。"""
    while True:
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
        cleanup_stale_uploads(settings.data_dir / "uploads")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时建历史库表并清理超期暂存（均幂等），后台每 24 小时再清理。"""
    init_db(default_db_path())
    cleanup_stale_uploads(settings.data_dir / "uploads")
    task = asyncio.create_task(_periodic_cleanup())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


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
