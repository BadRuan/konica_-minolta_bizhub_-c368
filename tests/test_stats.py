# tests/test_stats.py
"""运行统计测试：sheets 记录、存量回填、job_stats 与 GET /api/stats。"""

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.config import settings
from app.main import app
from app.models import JobCreate
from app.repository import jobs          # job_stats 等经模块引用
from app.services.ipp_client import IppClient

# 存量库旧式建表语句（无 upload_id / sheets 列），模拟升级前的 print_server.db
_OLD_SCHEMA = """
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    client_ip TEXT NOT NULL,
    printer TEXT NOT NULL,
    copies INTEGER NOT NULL,
    duplex TEXT NOT NULL,
    paper_size TEXT NOT NULL,
    page_range TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    status TEXT NOT NULL,
    ipp_job_id INTEGER,
    error TEXT
)
"""


def _job(**overrides) -> JobCreate:
    """构造一条打印历史记录（默认已提交 1 张），字段可覆盖。"""
    data = dict(
        filename="报告.pdf",
        client_ip="10.0.0.5",
        printer="bizhub",
        copies=1,
        duplex="单面",
        paper_size="A4",
        page_range="",
        submitted_at="2026-11-26T10:00:00+08:00",
        status="submitted",
        sheets=1,
    )
    data.update(overrides)
    return JobCreate(**data)


def _make_pdf(path: Path, pages: int = 1) -> Path:
    """生成指定页数的空白 PDF。"""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _upload(client: TestClient, tmp_path: Path, pages: int = 1) -> str:
    """上传一个指定页数的 PDF，返回 upload_id。"""
    pdf = _make_pdf(tmp_path / f"src{pages}.pdf", pages=pages)
    r = client.post(
        "/api/uploads",
        files={"file": ("报告.pdf", pdf.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 200
    return r.json()["upload_id"]


def test_print_single_side_copies_sheets(tmp_path, monkeypatch):
    """提交打印（1 页范围、份数 2、单面）后 job_stats = (1, 2, 1)。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(IppClient, "print_job", lambda self, *a, **k: 42)
    client = TestClient(app)
    upload_id = _upload(client, tmp_path, pages=1)
    r = client.post("/api/prints", json={
        "upload_id": upload_id, "page_range": "1", "copies": 2, "sides": "one-sided",
    })
    assert r.status_code == 200
    assert jobs.job_stats(jobs.default_db_path()) == (1, 2, 1)


def test_print_duplex_short_edge_sheets(tmp_path, monkeypatch):
    """双面（two-sided-short-edge、2 页、1 份）= (1, 1, 1)：双面按 2 页/张折算。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(IppClient, "print_job", lambda self, *a, **k: 42)
    client = TestClient(app)
    upload_id = _upload(client, tmp_path, pages=2)
    # 页码范围留空 → 页数按文件总页数（2 页）
    r = client.post("/api/prints", json={
        "upload_id": upload_id, "sides": "two-sided-short-edge",
    })
    assert r.status_code == 200
    assert jobs.job_stats(jobs.default_db_path()) == (1, 1, 1)


def test_test_page_one_sheet_each(tmp_path, monkeypatch):
    """测试页单页/双页各提交一次，sheet_count 各 +1（单页/双页均记 1 张）。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(IppClient, "print_job", lambda self, *a, **k: 42)
    client = TestClient(app)
    assert client.post("/api/prints/test", json={"sides": "one-sided"}).status_code == 200
    assert jobs.job_stats(jobs.default_db_path()) == (1, 1, 1)
    assert client.post(
        "/api/prints/test", json={"sides": "two-sided-long-edge"}
    ).status_code == 200
    assert jobs.job_stats(jobs.default_db_path()) == (2, 2, 1)


def test_stats_exclude_failed_and_pending(tmp_path):
    """failed / pending 不计入打印次数与用纸张数。"""
    db = tmp_path / "print_server.db"
    jobs.insert_job(db, _job(status="submitted", sheets=3))
    jobs.insert_job(db, _job(status="failed", sheets=5))
    jobs.insert_job(db, _job(status="pending", sheets=7))
    assert jobs.job_stats(db) == (1, 3, 1)


def test_backfill_sheets_idempotent(tmp_path):
    """存量记录回填 sheets（范围页数、双面折半、×份数），二次 init_db 不再变更、不覆盖已写入值。"""
    db = tmp_path / "print_server.db"
    rows = [
        # (page_range, copies, duplex, status, 回填后 sheets)
        ("1-2", 2, "单面", "submitted", 4),
        ("1-2", 1, "双面-短边", "submitted", 1),
        ("1-3", 1, "双面-长边", "submitted", 2),
        ("1-2,5", 1, "单面", "submitted", 3),
        ("", 3, "单面", "submitted", 3),
        ("1-2", 5, "双面-长边", "failed", 0),
        ("1-2", 5, "单面", "pending", 0),
    ]
    with sqlite3.connect(db) as conn:
        conn.execute(_OLD_SCHEMA)
        for page_range, copies, duplex, status, _expected in rows:
            conn.execute(
                "INSERT INTO jobs (filename, client_ip, printer, copies, duplex,"
                " paper_size, page_range, submitted_at, status)"
                " VALUES ('老记录.pdf', '10.0.0.5', 'bizhub', ?, ?, 'A4', ?,"
                " '2026-11-26T10:00:00+08:00', ?)",
                (copies, duplex, page_range, status),
            )
    jobs.init_db(db)
    with sqlite3.connect(db) as conn:
        first = [r[0] for r in conn.execute("SELECT sheets FROM jobs ORDER BY id")]
    assert first == [expected for *_, expected in rows]
    # 幂等：连续两次 init_db 数值不变
    jobs.init_db(db)
    with sqlite3.connect(db) as conn:
        second = [r[0] for r in conn.execute("SELECT sheets FROM jobs ORDER BY id")]
    assert second == first
    # 不覆盖已写入的 sheets
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE jobs SET sheets=99 WHERE id=1")
    jobs.init_db(db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT sheets FROM jobs WHERE id=1").fetchone()[0] == 99


def test_api_stats(tmp_path, monkeypatch):
    """GET /api/stats 返回 {print_count, sheet_count, device_count, since}。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    db = jobs.default_db_path()
    jobs.insert_job(db, _job(status="submitted", sheets=3))
    jobs.insert_job(db, _job(status="submitted", sheets=2))
    jobs.insert_job(db, _job(status="failed", sheets=9))
    client = TestClient(app)
    r = client.get("/api/stats")
    assert r.status_code == 200
    assert r.json() == {
        "print_count": 2, "sheet_count": 5, "device_count": 1, "since": "2026-11-26",
    }


def test_device_count_includes_pending(tmp_path):
    """device_count 统计全部状态的不同 client_ip：两个 IP（其一 pending）计 2。"""
    db = tmp_path / "print_server.db"
    jobs.insert_job(db, _job(client_ip="10.0.0.1", status="submitted", sheets=3))
    jobs.insert_job(db, _job(client_ip="10.0.0.2", status="pending", sheets=7))
    assert jobs.job_stats(db) == (1, 3, 2)


def test_device_count_empty_db(tmp_path):
    """空库 job_stats 为 (0, 0, 0)，device_count 不报错。"""
    db = tmp_path / "print_server.db"
    assert jobs.job_stats(db) == (0, 0, 0)
