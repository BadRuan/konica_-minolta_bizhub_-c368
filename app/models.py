"""共享 Pydantic 模型与业务异常。"""

from pydantic import BaseModel


class BusinessError(Exception):
    """业务异常：由统一异常处理器转换为 400 {"detail": ...}。"""


class JobCreate(BaseModel):
    """一条打印历史记录（入库前）。"""

    filename: str
    client_ip: str
    printer: str
    copies: int
    duplex: str
    paper_size: str
    page_range: str
    submitted_at: str
    status: str
    ipp_job_id: int | None = None
    error: str | None = None
    upload_id: str | None = None
    sheets: int = 0  # 本单用纸张数；0 表示历史回填/未打印，不计入统计


class JobOut(JobCreate):
    """一条打印历史记录（含主键 id，用于 API 响应）。"""

    id: int


class PrintRequest(BaseModel):
    """POST /api/prints 的请求体。"""

    upload_id: str
    filename: str = ""          # 前端回传的原始文件名；缺省时服务端用上传时记录的文件名
    copies: int = 1
    sides: str = "two-sided-long-edge"
    paper_size: str = "A4"
    page_range: str = ""
    scale_percent: int = 100  # 缩放百分比（10–400）；范围校验放在端点，保证 400 而非 422
    # 逐页旋转 {原文件页码(1-based): 0/90/180/270}，稀疏缺省不旋转；
    # 键值校验放在端点，保证 400 而非 422（宽松 dict：垃圾键值不触发 pydantic 422）
    page_rotations: dict = {}


class TestPageRequest(BaseModel):
    """POST /api/prints/test 的请求体。"""

    sides: str = "one-sided"  # 仅支持 one-sided / two-sided-long-edge；校验放端点保证 400
