"""历史记录仓储与 API 测试：插入/倒序查询、history 接口、client_ip 取值。"""

from starlette.requests import Request

from app.config import settings
from app.main import app
from app.models import JobCreate
from app.repository.jobs import default_db_path, insert_job, list_jobs
from fastapi.testclient import TestClient


def _job(filename: str, submitted_at: str) -> JobCreate:
    """构造一条完整的打印历史记录。"""
    return JobCreate(
        filename=filename,
        client_ip="10.0.0.5",
        printer="KONICA MINOLTA bizhub C368",
        copies=1,
        duplex="单面",
        paper_size="A4",
        page_range="",
        submitted_at=submitted_at,
        status="submitted",
        ipp_job_id=None,
        error=None,
    )


def test_insert_and_list_order(tmp_path):
    db = tmp_path / "print_server.db"
    for i in range(3):
        insert_job(db, _job(f"doc-{i}.pdf", f"2026-11-26T10:0{i}:00+08:00"))
    items = list_jobs(db)
    assert len(items) == 3
    # 倒序返回：最新插入的在最前
    assert [item.filename for item in items] == ["doc-2.pdf", "doc-1.pdf", "doc-0.pdf"]
    assert items[0].id > items[-1].id
    # limit 生效
    assert len(list_jobs(db, limit=2)) == 2


def test_history_api_returns_items(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    insert_job(default_db_path(), _job("报表.pdf", "2026-11-26T09:00:00+08:00"))
    client = TestClient(app)
    r = client.get("/api/history")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["filename"] == "报表.pdf"
    assert items[0]["copies"] == 1
    assert items[0]["duplex"] == "单面"
    assert items[0]["client_ip"] == "10.0.0.5"
    # limit 查询参数
    r2 = client.get("/api/history?limit=0")
    assert r2.status_code == 200
    assert r2.json()["items"] == []


def test_client_ip_xff():
    """带 X-Forwarded-For 时取第一个 IP（反代场景）。"""
    scope = {
        "type": "http",
        "headers": [(b"x-forwarded-for", b"10.0.0.9, 1.1.1.1")],
        "client": ("192.168.1.7", 12345),
    }
    from app.api.history import get_client_ip

    assert get_client_ip(Request(scope)) == "10.0.0.9"


def test_client_ip_direct():
    """无转发头时取直连地址（TestClient 的直连 host 为 testclient）。"""
    scope = {"type": "http", "headers": [], "client": ("testclient", 12345)}
    from app.api.history import get_client_ip

    assert get_client_ip(Request(scope)) == "testclient"
