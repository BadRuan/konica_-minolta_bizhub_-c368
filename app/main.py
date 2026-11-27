# app/main.py
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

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


@app.middleware("http")
async def no_cache_for_frontend(request: Request, call_next):
    """首页与静态资源禁用浏览器缓存：旧 app.js 会造成历史表格列错位。"""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response

# 前端静态资源（static/ 位于仓库根目录；vendor/pdfjs 由脚本或镜像构建下载）
_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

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


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    """单页首页（上传/预览/设置/状态/历史都在这一屏）。"""
    return FileResponse(_STATIC_DIR / "index.html")
