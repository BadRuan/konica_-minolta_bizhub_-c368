# tests/test_prints_api.py
"""打印提交 API 测试：写历史、非法页码范围、IPP 失败降级 LPR。"""

from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.config import settings
from app.main import app
from app.services.ipp_client import IppError, IppClient


def _make_pdf(path: Path, pages: int = 1) -> Path:
    """生成指定页数的空白 PDF。"""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _upload(client: TestClient, tmp_path: Path, filename: str = "报告.pdf") -> dict:
    """上传一个 1 页 PDF，返回响应体。"""
    pdf = _make_pdf(tmp_path / "src.pdf", pages=1)
    r = client.post(
        "/api/uploads",
        files={"file": (filename, pdf.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 200
    return r.json()


def test_print_writes_history(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    # 打印机不真实出纸：monkeypatch 掉 Print-Job
    monkeypatch.setattr(IppClient, "print_job", lambda self, *a, **k: 42)

    r = client.post("/api/prints", json={
        "upload_id": up["upload_id"],
        "filename": "会议纪要.pdf",
        "copies": 2,
        "sides": "two-sided-long-edge",
        "paper_size": "A4",
        "page_range": "1",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "submitted"
    assert body["job_id"] == 42

    items = client.get("/api/history").json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["filename"] == "会议纪要.pdf"
    assert item["copies"] == 2
    assert item["duplex"] == "双面-长边"
    assert item["paper_size"] == "A4"
    assert item["page_range"] == "1"
    assert item["client_ip"] == "testclient"
    assert item["status"] == "submitted"
    assert item["ipp_job_id"] == 42


def test_print_invalid_page_range_400_no_history(tmp_path, monkeypatch):
    """页码范围非法 → 400 且不新增历史（预检裁决：先校验后提交）。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    called = []

    def _boom(self, *a, **k):
        called.append(1)
        return 42

    monkeypatch.setattr(IppClient, "print_job", _boom)
    r = client.post("/api/prints", json={
        "upload_id": up["upload_id"],
        "page_range": "1-99",
    })
    assert r.status_code == 400
    assert "detail" in r.json()
    assert called == []          # 非法范围绝不能触发打印
    items = client.get("/api/history").json()["items"]
    assert items == []           # 且不写历史


def test_ipp_failure_falls_back_to_lpr(tmp_path, monkeypatch):
    """IPP 抛错时降级调用 lpr_client.submit；LPR 成功 → submitted。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)

    def _boom(self, *a, **k):
        raise IppError("模拟打印机拒绝")

    monkeypatch.setattr(IppClient, "print_job", _boom)
    lpr_calls = []

    def _fake_lpr(host, port, pdf_bytes, job_name):
        lpr_calls.append((host, port, job_name))

    monkeypatch.setattr("app.services.lpr_client.submit", _fake_lpr)

    r = client.post("/api/prints", json={"upload_id": up["upload_id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "submitted"
    assert len(lpr_calls) == 1
    assert lpr_calls[0][2] == up["filename"]
    items = client.get("/api/history").json()["items"]
    assert items[0]["status"] == "submitted"
