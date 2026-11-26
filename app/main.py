# app/main.py
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.history import router as history_router
from app.api.printer import router as printer_router
from app.api.prints import router as prints_router
from app.api.uploads import router as uploads_router
from app.models import BusinessError
from app.repository.jobs import default_db_path, init_db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时建历史库表（幂等）。"""
    init_db(default_db_path())
    yield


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
