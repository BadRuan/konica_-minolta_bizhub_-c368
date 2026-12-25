# tests/test_jobs_migration.py
"""jobs 表迁移与「上传即记录」仓储测试：旧库加列、pending 记录、按 upload_id 刷新。"""

import sqlite3
import threading

import pytest

from app.repository import jobs
from app.repository.jobs import create_upload_record, init_db, list_jobs

# 存量库的旧式建表语句（无 upload_id 列），模拟升级前的 print_server.db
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


def test_jobs_migration_adds_upload_id(tmp_path):
    """存量库（无 upload_id 列）init_db 后自动补列，老记录保留可读。"""
    db = tmp_path / "print_server.db"
    with sqlite3.connect(db) as conn:
        conn.execute(_OLD_SCHEMA)
        conn.execute(
            "INSERT INTO jobs (filename, client_ip, printer, copies, duplex,"
            " paper_size, page_range, submitted_at, status)"
            " VALUES ('老记录.pdf', '10.0.0.5', 'bizhub', 1, '单面', 'A4', '',"
            " '2026-11-26T10:00:00+08:00', 'submitted')"
        )
    init_db(db)
    with sqlite3.connect(db) as conn:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
    assert "upload_id" in cols
    items, _ = list_jobs(db)
    assert len(items) == 1
    assert items[0].filename == "老记录.pdf"
    assert items[0].upload_id is None      # 老记录无归属上传文件


def test_create_upload_record_pending(tmp_path):
    """上传成功即写一条「未打印」记录，字段取上传语义的默认值。"""
    db = tmp_path / "print_server.db"
    job_id = create_upload_record(db, "a" * 32, "合同.docx", "10.0.0.5")
    items, _ = list_jobs(db)
    assert len(items) == 1
    item = items[0]
    assert item.id == job_id
    assert item.status == "pending"
    assert item.upload_id == "a" * 32
    assert item.filename == "合同.docx"
    assert item.client_ip == "10.0.0.5"
    assert item.copies == 1
    assert item.duplex == "单面"
    assert item.paper_size == "A4"
    assert item.page_range == ""
    assert item.printer == ""
    assert item.submitted_at            # 上传时间（ISO）非空


def _seed_old_db(db):
    """构造一张只有旧列的存量库，供迁移相关测试复用。"""
    with sqlite3.connect(db) as conn:
        conn.execute(_OLD_SCHEMA)
        conn.execute(
            "INSERT INTO jobs (filename, client_ip, printer, copies, duplex,"
            " paper_size, page_range, submitted_at, status)"
            " VALUES ('老记录.pdf', '10.0.0.5', 'bizhub', 1, '单面', 'A4', '',"
            " '2026-11-26T10:00:00+08:00', 'submitted')"
        )


def test_init_db_rolls_back_all_ddl_on_failure(tmp_path, monkeypatch):
    """迁移中途失败时整体回滚：不留下只加了一半的列，存量数据不丢。"""
    db = tmp_path / "print_server.db"
    _seed_old_db(db)

    def _boom(_conn):
        raise RuntimeError("注入的回填失败")

    monkeypatch.setattr(jobs, "_backfill_sheets", _boom)
    with pytest.raises(RuntimeError, match="注入的回填失败"):
        jobs.init_db(db)

    with sqlite3.connect(db) as conn:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
        names = [row[0] for row in conn.execute("SELECT filename FROM jobs")]
    assert "upload_id" not in cols
    assert "sheets" not in cols
    assert names == ["老记录.pdf"]


def test_init_db_backs_up_before_migration(tmp_path):
    """首次迁移前生成 .bak 快照，内容为迁移前 schema 与存量数据。"""
    db = tmp_path / "print_server.db"
    _seed_old_db(db)
    jobs.init_db(db)

    backup = db.with_name(db.name + ".bak")
    assert backup.is_file()
    with sqlite3.connect(backup) as conn:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
        names = [row[0] for row in conn.execute("SELECT filename FROM jobs")]
    assert "upload_id" not in cols      # 备份 = 迁移前状态
    assert "sheets" not in cols
    assert names == ["老记录.pdf"]


def test_init_db_skips_on_hot_path_and_reinits_when_file_removed(tmp_path, monkeypatch):
    """已初始化的库：后续读写不再跑迁移；库文件被删后重新初始化。"""
    db = tmp_path / "print_server.db"
    init_db(db)

    calls = 0
    real_once = jobs._init_db_once

    def _counting(path):
        nonlocal calls
        calls += 1
        real_once(path)

    monkeypatch.setattr(jobs, "_init_db_once", _counting)
    init_db(db)
    init_db(db)
    assert calls == 0, "已初始化的库不应重复进入迁移热路径"

    db.unlink()
    init_db(db)
    assert calls == 1
    assert db.is_file()


def test_init_db_concurrent_is_idempotent(tmp_path):
    """并发首次迁移：多线程同时 init_db 不报错，schema 完整、存量数据不丢。"""
    db = tmp_path / "print_server.db"
    _seed_old_db(db)
    n = 6
    barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def _worker():
        try:
            barrier.wait()
            jobs.init_db(db)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    with sqlite3.connect(db) as conn:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
        count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    assert "upload_id" in cols and "sheets" in cols
    assert count == 1
