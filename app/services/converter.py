"""文档转换：pdf 直通、图片经 Pillow 转 PDF、Office 文档经 LibreOffice（soffice）转 PDF。"""

import shutil
import subprocess
import threading
from pathlib import Path

from PIL import Image

from app.config import Settings

# 串行化 soffice 调用：LibreOffice 不支持并发实例，同时转换会互相抢占
convert_lock = threading.Lock()

_PDF_EXTS = {".pdf"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif"}
_OFFICE_EXTS = {".doc", ".docx", ".xls", ".xlsx"}


class ConvertError(Exception):
    """转换业务异常，消息面向用户。"""


def convert_to_pdf(src: Path, *, settings: Settings, timeout: int) -> Path:
    """把 src 转成同目录下的 PDF 并返回路径；pdf 直通，图片用 Pillow，Office 用 soffice。"""
    ext = src.suffix.lower()
    dest = src.with_suffix(".pdf")
    if ext in _PDF_EXTS:
        # 直通：源已是 PDF，同名时无需自我复制
        if dest != src:
            shutil.copy2(src, dest)
        return dest
    if ext in _IMAGE_EXTS:
        return _image_to_pdf(src, dest)
    if ext in _OFFICE_EXTS:
        return _office_to_pdf(src, dest, settings=settings, timeout=timeout)
    raise ConvertError(f"不支持的文件类型：{src.name}（{ext}），仅支持 pdf / 常见图片 / Office 文档")


def _image_to_pdf(src: Path, dest: Path) -> Path:
    """用 Pillow 把单张图片存成单页 PDF。"""
    try:
        with Image.open(src) as img:
            img.convert("RGB").save(dest, "PDF")
    except OSError as exc:
        raise ConvertError(f"图片读取或转换失败：{src.name}（{exc}）") from exc
    return dest


def _office_to_pdf(src: Path, dest: Path, *, settings: Settings, timeout: int) -> Path:
    """调用 soffice 无头转换；超时/非零退出/启动失败一律转成 ConvertError。"""
    effective_timeout = timeout or settings.convert_timeout
    cmd = ["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(src.parent), str(src)]
    try:
        with convert_lock:
            result = subprocess.run(cmd, capture_output=True, timeout=effective_timeout)
    except subprocess.TimeoutExpired as exc:
        raise ConvertError(f"文档转换超时（超过 {effective_timeout} 秒）：{src.name}") from exc
    except OSError as exc:
        raise ConvertError(f"无法启动 LibreOffice（soffice）：{exc}") from exc
    if result.returncode != 0:
        stderr_tail = result.stderr.decode("utf-8", errors="replace")[-500:]
        raise ConvertError(f"文档转换失败：{src.name}\n{stderr_tail}")
    if not dest.exists():
        raise ConvertError(f"文档转换失败：未生成 {dest.name}")
    return dest
