# app/api/prints.py
"""打印提交 API：页面范围预检 → 抽页 → IPP Print-Job → 降级 LPR → 写历史。"""

import logging
from datetime import datetime

from fastapi import APIRouter, Request

from app.api.history import get_client_ip
from app.api.uploads import stored_filename, upload_pdf_path
from app.config import settings
from app.models import BusinessError, JobCreate, PrintRequest
from app.repository.jobs import default_db_path, insert_job, update_job_for_print
from app.services import lpr_client
from app.services.ipp_client import IppClient, IppError
from app.services.pdf_utils import (
    PageRangeError,
    extract_pages,
    fit_to_media,
    page_count,
    parse_page_range,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# sides → 历史记录里的中文双面字段（设计文档：单面 / 双面-长边 / 双面-短边）
_DUPLEX_TEXT = {
    "one-sided": "单面",
    "two-sided-long-edge": "双面-长边",
    "two-sided-short-edge": "双面-短边",
}

# 纸张 → IPP media 值（设计文档：A4/A3）
_MEDIA_BY_PAPER = {
    "A4": "iso_a4_210x297mm",
    "A3": "iso_a3_297x420mm",
}


def _resolve_media(paper_size: str) -> str:
    """把纸张参数映射为 IPP media 值（已知 ISO 值原样放行）。"""
    if paper_size in _MEDIA_BY_PAPER:
        return _MEDIA_BY_PAPER[paper_size]
    if paper_size in _MEDIA_BY_PAPER.values():
        return paper_size
    raise BusinessError(f"不支持的纸张：{paper_size}（支持 A4 / A3）")


@router.post("/api/prints")
def create_print(payload: PrintRequest, request: Request) -> dict[str, object]:
    """提交打印作业；IPP 失败降级 LPR，无论成败都写入历史。"""
    pdf_path = upload_pdf_path(payload.upload_id)
    if pdf_path is None or not pdf_path.is_file():
        raise BusinessError("上传文件不存在或已过期，请重新上传")

    # —— 提交前预检：参数非法一律 400，既不打印也不写历史 ——
    pages = None
    if payload.page_range:
        try:
            pages = parse_page_range(payload.page_range, page_count(pdf_path))
        except PageRangeError as exc:
            raise BusinessError(str(exc)) from exc
    if payload.copies < 1:
        raise BusinessError("份数至少为 1")
    if payload.copies > 999:
        raise BusinessError(f"份数超出范围：{payload.copies}（允许 1–999）")
    if not 10 <= payload.scale_percent <= 400:
        raise BusinessError(f"缩放比例超出范围：{payload.scale_percent}%（允许 10–400）")
    if payload.sides not in _DUPLEX_TEXT:
        raise BusinessError(f"不支持的单双面选项：{payload.sides}（one-sided / "
                            "two-sided-long-edge / two-sided-short-edge）")
    media = _resolve_media(payload.paper_size)
    filename = payload.filename or stored_filename(payload.upload_id) or payload.upload_id

    doc_path = pdf_path
    if pages is not None:
        doc_path = pdf_path.with_name(f"{payload.upload_id}.range.pdf")
        extract_pages(pdf_path, pages, doc_path)
    # 页面尺寸必须归一到所选 media：真机对页面尺寸≠media 的作业置 stopped；
    # 100% 且页面已匹配时 fit_to_media 返回原文件不重写
    doc_path = fit_to_media(
        doc_path,
        media,
        payload.scale_percent,
        pdf_path.with_name(f"{payload.upload_id}_fit.pdf"),
    )
    pdf_bytes = doc_path.read_bytes()

    status, ipp_job_id, detail = "submitted", None, None
    try:
        ipp_job_id = IppClient(settings.printer_uri).print_job(
            pdf_bytes, filename,
            copies=payload.copies, sides=payload.sides, media=media,
        )
    except IppError as ipp_exc:
        logger.warning("IPP 提交失败，降级 LPR：%s", ipp_exc)
        try:
            lpr_client.submit(
                settings.lpr_host, settings.lpr_port, pdf_bytes, filename
            )
            detail = f"IPP 提交失败，已降级 LPR：{ipp_exc}"
        except (lpr_client.LprError, OSError) as lpr_exc:
            status = "failed"
            detail = f"IPP：{ipp_exc}；LPR：{lpr_exc}"
            logger.error("IPP 与 LPR 均失败：%s", detail)

    job = JobCreate(
        filename=filename,
        client_ip=get_client_ip(request),
        printer=settings.printer_name,
        copies=payload.copies,
        duplex=_DUPLEX_TEXT[payload.sides],
        paper_size=payload.paper_size,
        page_range=payload.page_range,
        submitted_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        status=status,
        ipp_job_id=ipp_job_id,
        error=detail if status == "failed" else None,
        upload_id=payload.upload_id,
    )
    # 以上传文件为单位：刷新该 upload_id 的记录；找不到（存量库）则回退老行为新增一行
    if not update_job_for_print(default_db_path(), payload.upload_id, job):
        insert_job(default_db_path(), job)
    return {"status": status, "job_id": ipp_job_id, "detail": detail}
