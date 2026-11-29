# tests/test_uploads_api.py
"""上传 API 测试：预览返回、扩展名白名单、未知 id 404（Review Focus #4）。"""

from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.config import settings
from app.main import app


def _make_pdf(path: Path, pages: int = 1) -> Path:
    """生成指定页数的空白 PDF。"""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _client(tmp_path, monkeypatch) -> TestClient:
    """数据目录指向 tmp 的测试客户端。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    return TestClient(app)


def test_upload_pdf_returns_preview(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    pdf = _make_pdf(tmp_path / "src.pdf", pages=1)
    r = client.post(
        "/api/uploads",
        files={"file": ("会议纪要.pdf", pdf.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["filename"] == "会议纪要.pdf"
    assert body["page_count"] == 1
    assert body["preview_url"] == f"/api/uploads/{body['upload_id']}/pdf"
    # 预览可取回 PDF
    preview = client.get(body["preview_url"])
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "application/pdf"


def test_upload_unsupported_ext_400(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.post(
        "/api/uploads",
        files={"file": ("note.txt", b"hello", "text/plain")},
    )
    assert r.status_code == 400
    assert "txt" in r.json()["detail"]


def test_upload_renamed_garbage_is_readable_400(tmp_path, monkeypatch):
    """扩展名是 pdf 但内容不是：必须 400 可读错误，不能 500。"""
    client = _client(tmp_path, monkeypatch)
    r = client.post(
        "/api/uploads",
        files={"file": ("fake.pdf", b"not a pdf at all", "application/pdf")},
    )
    assert r.status_code == 400
    assert "detail" in r.json()


def test_upload_convert_failure_cleans_staged(tmp_path, monkeypatch):
    """转换失败 → 400 且清理 .orig/.staged/.name 半成品，失败重试不累积垃圾。"""
    client = _client(tmp_path, monkeypatch)
    r = client.post(
        "/api/uploads",
        files={"file": ("bad.docx", b"not a real docx", "application/octet-stream")},
    )
    assert r.status_code == 400
    assert "detail" in r.json()
    uploads = tmp_path / "uploads"
    assert list(uploads.iterdir()) == [], "失败后 uploads 目录不应残留任何半成品"


def test_preview_404_unknown_id(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.get(f"/api/uploads/{'0' * 32}/pdf")
    assert r.status_code == 404


def test_uploads_pending_record(tmp_path, monkeypatch):
    """上传成功即写历史：status=pending（未打印），upload_id 对上。"""
    client = _client(tmp_path, monkeypatch)
    pdf = _make_pdf(tmp_path / "src.pdf", pages=1)
    r = client.post(
        "/api/uploads",
        files={"file": ("报告.pdf", pdf.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 200
    body = r.json()
    items = client.get("/api/history").json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["filename"] == "报告.pdf"
    assert item["status"] == "pending"
    assert item["upload_id"] == body["upload_id"]
