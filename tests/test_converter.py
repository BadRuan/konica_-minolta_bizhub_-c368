"""文档转换测试：pdf 直通、图片转 PDF、不支持扩展名、Office 转换（真实 soffice 缺席时跳过，另以 mock 覆盖 soffice 分支）。"""

import shutil
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from app.config import Settings
from app.services.converter import ConvertError, convert_lock, convert_to_pdf


def _settings() -> Settings:
    return Settings()


# ---------- brief 四个测试 ----------

def test_pdf_passthrough(tmp_path: Path):
    """pdf 直通：返回同目录、同内容的 PDF。"""
    src = tmp_path / "report.pdf"
    payload = b"%PDF-1.4 fake content"
    src.write_bytes(payload)
    out = convert_to_pdf(src, settings=_settings(), timeout=10)
    assert out.parent == tmp_path
    assert out.suffix == ".pdf"
    assert out.read_bytes() == payload


def test_image_to_pdf(tmp_path: Path):
    """图片经 Pillow 转成 1 页 PDF（pypdf 读回页数=1）。"""
    from PIL import Image

    from pypdf import PdfReader

    src = tmp_path / "photo.png"
    Image.new("RGB", (60, 80), "red").save(src)
    out = convert_to_pdf(src, settings=_settings(), timeout=10)
    assert out == tmp_path / "photo.pdf"
    assert len(PdfReader(str(out)).pages) == 1


def test_unsupported_extension_raises(tmp_path: Path):
    """不支持的扩展名必须抛 ConvertError，且消息含该扩展名。"""
    src = tmp_path / "notes.xyz"
    src.write_bytes(b"data")
    with pytest.raises(ConvertError) as exc_info:
        convert_to_pdf(src, settings=_settings(), timeout=10)
    assert ".xyz" in str(exc_info.value)


def _make_docx(path: Path) -> None:
    """手工拼一个最小合法 docx（三件套：[Content_Types].xml / _rels/.rels / word/document.xml）。"""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>',
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>hello</w:t></w:r></w:p></w:body></w:document>",
        )


@pytest.mark.skipif(shutil.which("soffice") is None, reason="本机未安装 LibreOffice（soffice）")
def test_office_conversion(tmp_path: Path):
    """真实 soffice 转 docx → PDF；本机无 LibreOffice 时跳过。"""
    src = tmp_path / "doc.docx"
    _make_docx(src)
    out = convert_to_pdf(src, settings=_settings(), timeout=60)
    assert out == tmp_path / "doc.pdf"
    assert out.read_bytes().startswith(b"%PDF")


# ---------- soffice 分支的离线 mock 测试（不依赖 LibreOffice 安装） ----------

def test_office_conversion_mocked(tmp_path: Path):
    """假 soffice 落一个 PDF：返回同目录 pdf，且调用期间 convert_lock 必须被持有。"""
    src = tmp_path / "doc.docx"
    src.write_bytes(b"docx-bytes")
    lock_held: dict[str, bool] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        lock_held["held"] = convert_lock.locked()
        outdir = Path(cmd[cmd.index("--outdir") + 1])
        (outdir / "doc.pdf").write_bytes(b"%PDF-1.4 fake")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    with patch("app.services.converter.subprocess.run", side_effect=fake_run) as run_mock:
        out = convert_to_pdf(src, settings=_settings(), timeout=7)
    assert out == tmp_path / "doc.pdf"
    assert out.read_bytes().startswith(b"%PDF")
    assert lock_held["held"] is True  # convert_lock 包住 soffice 调用
    assert run_mock.call_args.kwargs["timeout"] == 7
    assert run_mock.call_args.kwargs["capture_output"] is True


def test_timeout_falls_back_to_settings(tmp_path: Path):
    """timeout 传 0 时回落到 settings.convert_timeout。"""
    src = tmp_path / "doc.docx"
    src.write_bytes(b"docx-bytes")
    settings = _settings()

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    with patch("app.services.converter.subprocess.run", side_effect=fake_run) as run_mock:
        # 假 soffice 未真正落文件，先补一个让存在性检查通过
        (tmp_path / "doc.pdf").write_bytes(b"%PDF")
        convert_to_pdf(src, settings=settings, timeout=0)
    assert run_mock.call_args.kwargs["timeout"] == settings.convert_timeout


def test_office_nonzero_exit_raises(tmp_path: Path):
    """soffice 非零退出：ConvertError，消息含 stderr 尾部。"""
    src = tmp_path / "doc.docx"
    src.write_bytes(b"docx-bytes")
    stderr = b"warning: something\nError: broken filter at line 42\n"
    with patch(
        "app.services.converter.subprocess.run",
        return_value=subprocess.CompletedProcess(["soffice"], 1, stdout=b"", stderr=stderr),
    ):
        with pytest.raises(ConvertError) as exc_info:
            convert_to_pdf(src, settings=_settings(), timeout=5)
    assert "broken filter at line 42" in str(exc_info.value)


def test_office_timeout_raises(tmp_path: Path):
    """soffice 超时：ConvertError（中文消息），不是 TimeoutExpired 泄漏。"""
    src = tmp_path / "doc.docx"
    src.write_bytes(b"docx-bytes")

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

    with patch("app.services.converter.subprocess.run", side_effect=fake_run):
        with pytest.raises(ConvertError, match="超时"):
            convert_to_pdf(src, settings=_settings(), timeout=5)


def test_soffice_missing_raises_convert_error(tmp_path: Path):
    """本机无 soffice（FileNotFoundError）：转成 ConvertError，不泄漏 OSError。"""
    src = tmp_path / "doc.docx"
    src.write_bytes(b"docx-bytes")
    with patch(
        "app.services.converter.subprocess.run",
        side_effect=FileNotFoundError(2, "No such file or directory", "soffice"),
    ):
        with pytest.raises(ConvertError, match="soffice"):
            convert_to_pdf(src, settings=_settings(), timeout=5)
