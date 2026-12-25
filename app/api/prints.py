# app/api/prints.py
"""打印提交 API：页面范围预检 → 抽页 → IPP Print-Job → 降级 LPR → 写历史。"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, Request

from app.api.history import get_client_ip
from app.api.uploads import stored_filename, upload_pdf_path
from app.config import settings
from app.models import BusinessError, JobCreate, PrintRequest, TestPageRequest
from app.repository.jobs import default_db_path, insert_job, update_job_for_print
from app.services import lpr_client
from app.services.discovery import get_discovery
from app.services.ipp_client import IppClient, IppError

if TYPE_CHECKING:
    from app.services.discovery import PrinterDiscovery

from app.testpage import generate_test_pdf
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


def _as_int(value: object) -> int | None:
    """把 JSON 里形似整数的值（int 或纯数字字符串）转成 int，其余返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("-").isdigit() and text.lstrip("-"):
            return int(text)
    return None


def _checked_page_rotations(raw: dict) -> dict[int, int]:
    """校验逐页旋转映射并归一为 {int 页码: int 角度}；非法键/值 → 400 中文错误。"""
    rotations: dict[int, int] = {}
    for key, value in (raw or {}).items():
        page_no = _as_int(key)
        if page_no is None or page_no < 1:
            raise BusinessError(f"旋转页码非法：{key}（页码须为正整数）")
        angle = _as_int(value)
        if angle not in (0, 90, 180, 270):
            raise BusinessError(f"旋转角度非法：{value}（允许 0、90、180、270）")
        rotations[page_no] = angle
    return rotations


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
    rotations = _checked_page_rotations(payload.page_rotations)
    if payload.sides not in _DUPLEX_TEXT:
        raise BusinessError(f"不支持的单双面选项：{payload.sides}（one-sided / "
                            "two-sided-long-edge / two-sided-short-edge）")
    media = _resolve_media(payload.paper_size)
    filename = payload.filename or stored_filename(payload.upload_id) or payload.upload_id

    # 派生临时文件（抽页/归一化）仅本次提交用，用完即删，不随原件长期堆积
    range_path = pdf_path.with_name(f"{payload.upload_id}.range.pdf")
    fit_path = pdf_path.with_name(f"{payload.upload_id}_fit.pdf")
    doc_path = pdf_path
    fit_rotations = rotations
    try:
        if pages is not None:
            doc_path = range_path
            extract_pages(pdf_path, pages, doc_path)
            # 页码语义=原文件页码：换算成抽页后文档的页序，每页取自身角度
            fit_rotations = {j: rotations[p] for j, p in enumerate(pages, 1) if p in rotations}
        # 用纸张数：页码范围页数或整份页数，双面每张 2 页，再乘份数
        sheet_pages = len(pages) if pages is not None else page_count(pdf_path)
        per_sheet = 2 if payload.sides != "one-sided" else 1
        sheets = -(-sheet_pages // per_sheet) * payload.copies
        # 页面尺寸必须归一到所选 media：真机对页面尺寸≠media 的作业置 stopped；
        # 100% 且页面已匹配时 fit_to_media 返回原文件不重写
        doc_path = fit_to_media(
            doc_path,
            media,
            payload.scale_percent,
            fit_path,
            page_rotations=fit_rotations,
        )
        pdf_bytes = doc_path.read_bytes()
        return _submit_and_record(
            request, pdf_bytes, filename,
            copies=payload.copies, sides=payload.sides, paper_size=payload.paper_size,
            page_range=payload.page_range, media=media, upload_id=payload.upload_id,
            sheets=sheets,
        )
    finally:
        for derived in (range_path, fit_path):
            if derived != pdf_path:
                derived.unlink(missing_ok=True)


@router.post("/api/prints/test")
def create_test_print(payload: TestPageRequest, request: Request) -> dict[str, object]:
    """提交打印测试页：内置生成 A4 测试页 PDF 并写入历史（upload_id=NULL，每次新插）。"""
    pdf_bytes = generate_test_pdf(payload.sides)  # sides 非法抛 BusinessError → 400
    filename = (
        "打印测试页（双面）" if payload.sides == "two-sided-long-edge" else "打印测试页（单面）"
    )
    return _submit_and_record(
        request, pdf_bytes, filename,
        copies=1, sides=payload.sides, paper_size="A4", page_range="",
        media=_resolve_media("A4"), upload_id=None,
        sheets=1,  # 测试页固定 1 张
    )


def _print_via_ipp(
    ipp_uri: str, pdf_bytes: bytes, filename: str,
    copies: int, sides: str, media: str,
) -> int:
    return IppClient(ipp_uri).print_job(
        pdf_bytes, filename, copies=copies, sides=sides, media=media,
    )


def _rediscover_uri(discovery: PrinterDiscovery) -> str | None:
    """IPP 失败后强制重新发现；失败只记日志，由调用方决定后续动作。"""
    try:
        discovery.refresh()
    except Exception as exc:      # noqa: BLE001 —— 发现失败不能阻断打印主流程
        logger.warning("打印失败后重新发现打印机失败：%s", exc)
        return None
    return discovery.ipp_uri()


def _submit_and_record(
    request: Request,
    pdf_bytes: bytes,
    filename: str,
    *,
    copies: int,
    sides: str,
    paper_size: str,
    page_range: str,
    media: str,
    upload_id: str | None,
    sheets: int,
) -> dict[str, object]:
    """IPP 提交（失败降 LPR），把结果写入历史并返回接口响应体。

    upload_id 非空时刷新该上传文件的记录，找不到则回退老行为新增一行；
    为 None（打印测试页）时每次新增一行。
    """
    status, ipp_job_id, detail = "submitted", None, None
    discovery = get_discovery()
    ipp_uri = discovery.ipp_uri()
    ipp_exc: IppError | None = None
    try:
        ipp_job_id = _print_via_ipp(ipp_uri, pdf_bytes, filename, copies, sides, media)
    except IppError as exc:
        ipp_exc = exc
        logger.warning("IPP 提交失败，尝试重新发现打印机：%s", exc)
        new_uri = _rediscover_uri(discovery)
        if new_uri and new_uri != ipp_uri:
            try:
                ipp_job_id = _print_via_ipp(
                    new_uri, pdf_bytes, filename, copies, sides, media
                )
                ipp_exc = None
            except IppError as retry_exc:
                ipp_exc = retry_exc
                logger.warning("打印机新地址 %s 仍失败：%s", new_uri, retry_exc)
    if ipp_exc is not None:
        try:
            lpr_client.submit(
                discovery.lpr_host(), settings.lpr_port, pdf_bytes, filename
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
        copies=copies,
        duplex=_DUPLEX_TEXT[sides],
        paper_size=paper_size,
        page_range=page_range,
        submitted_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        status=status,
        ipp_job_id=ipp_job_id,
        error=detail if status == "failed" else None,
        upload_id=upload_id,
        sheets=sheets,
    )
    # 以上传文件为单位：刷新该 upload_id 的记录；找不到（存量库）则回退老行为新增一行
    if upload_id is None or not update_job_for_print(default_db_path(), upload_id, job):
        insert_job(default_db_path(), job)
    return {"status": status, "job_id": ipp_job_id, "detail": detail}
