# app/api/uploads.py
"""文件上传与 PDF 预览 API。"""

import re
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from app.api.history import get_client_ip
from app.config import settings
from app.models import BusinessError
from app.repository.jobs import create_upload_record, default_db_path
from app.services.converter import ConvertError, convert_to_pdf
from app.services.pdf_utils import page_count

router = APIRouter()

# 扩展名白名单（小写比较；设计文档 §支持格式）
ALLOWED_EXTS: set[str] = {"png", "jpg", "jpeg", "gif", "doc", "docx", "xls", "xlsx", "pdf"}

_ID_RE = re.compile(r"[0-9a-f]{32}")  # upload_id = uuid4().hex，兼作路径穿越防护


def upload_pdf_path(upload_id: str) -> Path | None:
    """转换后 PDF 的路径；upload_id 非法返回 None。"""
    if not _ID_RE.fullmatch(upload_id):
        return None
    return settings.data_dir / "uploads" / f"{upload_id}.pdf"


def stored_filename(upload_id: str) -> str:
    """上传时记录的原始文件名；无记录返回空串。"""
    if not _ID_RE.fullmatch(upload_id):
        return ""
    try:
        return (settings.data_dir / "uploads" / f"{upload_id}.name").read_text(
            encoding="utf-8"
        )
    except OSError:
        return ""


@router.post("/api/uploads")
async def upload(request: Request, file: UploadFile = File(...)) -> dict[str, object]:
    """接收 multipart 文件，转成 PDF 并返回预览信息；上传成功即写一条「未打印」历史。"""
    ext = Path(file.filename or "").suffix.lstrip(".").lower()
    if ext not in ALLOWED_EXTS:
        raise BusinessError(
            f"不支持的文件类型：{ext or '（无扩展名）'}，仅支持 {'、'.join(sorted(ALLOWED_EXTS))}"
        )

    upload_id = uuid4().hex
    uploads_dir = settings.data_dir / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    # 原件存 .orig；同时按真实扩展名另存一份供 converter 识别后缀
    orig = uploads_dir / f"{upload_id}.orig"
    staged = uploads_dir / f"{upload_id}.{ext}"
    limit = settings.max_upload_mb * 1024 * 1024
    size = 0
    oversized = False
    with orig.open("wb") as fh_orig, staged.open("wb") as fh_staged:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                oversized = True
                break
            fh_orig.write(chunk)
            fh_staged.write(chunk)
    if oversized:
        orig.unlink(missing_ok=True)
        staged.unlink(missing_ok=True)
        raise HTTPException(
            status_code=413, detail=f"文件超过 {settings.max_upload_mb} MB 上限"
        )
    (uploads_dir / f"{upload_id}.name").write_text(
        file.filename or "", encoding="utf-8"
    )

    try:
        pdf = convert_to_pdf(staged, settings=settings, timeout=settings.convert_timeout)
    except ConvertError as exc:
        # 转换失败：清理已写入的半成品，失败重试不累积垃圾
        # （成功后的暂存清理仍按 README「不自动清理」处理）
        orig.unlink(missing_ok=True)
        staged.unlink(missing_ok=True)
        (uploads_dir / f"{upload_id}.name").unlink(missing_ok=True)
        raise BusinessError(str(exc)) from exc
    if staged != pdf:
        staged.unlink(missing_ok=True)  # 非 pdf 的中间副本转换后即弃

    try:
        pages = page_count(pdf)
    except Exception as exc:  # pypdf 对损坏/伪 PDF 抛出的类型不一，统一转可读错误
        raise BusinessError(f"文件无法解析为 PDF：{exc}") from exc

    # 上传即入库：写一条「未打印」历史，打印时按 upload_id 刷新该条
    create_upload_record(
        default_db_path(), upload_id, file.filename or upload_id, get_client_ip(request)
    )

    return {
        "upload_id": upload_id,
        "filename": file.filename,
        "page_count": pages,
        "preview_url": f"/api/uploads/{upload_id}/pdf",
    }


@router.get("/api/uploads/{upload_id}/pdf")
def preview(upload_id: str) -> FileResponse:
    """返回转换后的 PDF，供前端 pdf.js 预览；不存在则 404。"""
    path = upload_pdf_path(upload_id)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="预览文件不存在")
    return FileResponse(path, media_type="application/pdf")
