# tests/test_uploads_api.py
"""上传 API 测试：预览返回、扩展名白名单、未知 id 404（Review Focus #4）。"""

import threading
from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.api import uploads as uploads_api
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
    # 不再双写无用的 .orig：上传目录只留 pdf 与文件名记录
    uploads_dir = tmp_path / "uploads"
    assert list(uploads_dir.glob("*.orig")) == []
    assert sorted(p.suffix for p in uploads_dir.iterdir()) == [".name", ".pdf"]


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
    """转换失败 → 400 且清理 .staged/.name 半成品，失败重试不累积垃圾。"""
    client = _client(tmp_path, monkeypatch)
    r = client.post(
        "/api/uploads",
        files={"file": ("bad.docx", b"not a real docx", "application/octet-stream")},
    )
    assert r.status_code == 400
    assert "detail" in r.json()
    uploads = tmp_path / "uploads"
    assert list(uploads.iterdir()) == [], "失败后 uploads 目录不应残留任何半成品"


def test_upload_page_count_failure_cleans_partial(tmp_path, monkeypatch):
    """转换成功但解析失败（损坏 PDF）→ 400 且不残留孤儿 pdf/name。"""
    client = _client(tmp_path, monkeypatch)
    pdf = _make_pdf(tmp_path / "src.pdf", pages=1)

    def _boom(_path):
        raise RuntimeError("注入的解析失败")

    monkeypatch.setattr(uploads_api, "page_count", _boom)
    r = client.post(
        "/api/uploads",
        files={"file": ("坏文件.pdf", pdf.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 400
    assert "无法解析" in r.json()["detail"]
    uploads = tmp_path / "uploads"
    assert list(uploads.iterdir()) == [], "解析失败后 uploads 目录不应残留半成品"


def test_upload_converts_off_event_loop(tmp_path, monkeypatch):
    """转换/解析放线程池：阻塞转换期间不占住事件循环（可从其他线程查到在途上传）。"""
    client = _client(tmp_path, monkeypatch)
    pdf = _make_pdf(tmp_path / "src.pdf", pages=1)
    entered = threading.Event()
    release = threading.Event()
    ran_on_loop: list[bool] = []
    real_convert = uploads_api.convert_to_pdf

    def _blocking_convert(*args, **kwargs):
        try:
            import asyncio
            asyncio.get_running_loop()
            ran_on_loop.append(True)   # 在事件循环线程里 = 阻塞风险
        except RuntimeError:
            ran_on_loop.append(False)
        entered.set()
        assert release.wait(timeout=5), "测试未放行转换"
        return real_convert(*args, **kwargs)

    monkeypatch.setattr(uploads_api, "convert_to_pdf", _blocking_convert)
    result: dict[str, object] = {}

    def _upload():
        result["r"] = client.post(
            "/api/uploads",
            files={"file": ("报告.pdf", pdf.read_bytes(), "application/pdf")},
        )

    worker = threading.Thread(target=_upload)
    worker.start()
    assert entered.wait(timeout=5), "上传未进入转换阶段"
    # 转换在返期间，健康接口仍能正常响应（事件循环未被占住）
    health = client.get("/api/health")
    assert health.status_code == 200
    release.set()
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert ran_on_loop == [False]
    assert result["r"].status_code == 200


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
