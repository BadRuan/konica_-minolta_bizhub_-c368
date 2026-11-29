# app/repository/jobs.py
"""打印历史的 SQLite 仓储：建表、插入、按提交时间倒序查询。"""

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from app.config import settings
from app.models import JobCreate, JobOut

logger = logging.getLogger(__name__)

# 建表语句：字段与设计文档“历史记录表”一一对应
_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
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
    error TEXT,
    upload_id TEXT
)
"""


def default_db_path() -> Path:
    """当前配置下的历史库文件路径。"""
    return settings.data_dir / "print_server.db"


def init_db(db_path: Path) -> None:
    """确保历史库存在（幂等；WAL 模式）；存量库自动补 upload_id 列，老数据保留。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(_SCHEMA)
        cols = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
        if "upload_id" not in cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN upload_id TEXT")


def insert_job(db_path: Path, job: JobCreate) -> int:
    """插入一条历史记录，返回自增 id。"""
    init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute(
            "INSERT INTO jobs (filename, client_ip, printer, copies, duplex,"
            " paper_size, page_range, submitted_at, status, ipp_job_id, error, upload_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                job.filename,
                job.client_ip,
                job.printer,
                job.copies,
                job.duplex,
                job.paper_size,
                job.page_range,
                job.submitted_at,
                job.status,
                job.ipp_job_id,
                job.error,
                job.upload_id,
            ),
        )
        job_id = cursor.lastrowid
    logger.info(
        "历史记录已写入：job_id=%s client_ip=%s filename=%s status=%s",
        job_id, job.client_ip, job.filename, job.status,
    )
    return job_id


def create_upload_record(
    db_path: Path, upload_id: str, filename: str, client_ip: str
) -> int:
    """上传成功即写一条「未打印」记录，返回自增 id（打印时按 upload_id 刷新该记录）。"""
    return insert_job(db_path, JobCreate(
        filename=filename,
        client_ip=client_ip,
        printer="",
        copies=1,
        duplex="单面",
        paper_size="A4",
        page_range="",
        submitted_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        status="pending",
        upload_id=upload_id,
    ))


def update_job_for_print(db_path: Path, upload_id: str, job: JobCreate) -> bool:
    """按 upload_id 整行刷新为最新打印参数与时间；命中返回 True，无记录返回 False。"""
    init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute(
            "UPDATE jobs SET filename=?, client_ip=?, printer=?, copies=?, duplex=?,"
            " paper_size=?, page_range=?, submitted_at=?, status=?, ipp_job_id=?, error=?"
            " WHERE upload_id=?",
            (
                job.filename,
                job.client_ip,
                job.printer,
                job.copies,
                job.duplex,
                job.paper_size,
                job.page_range,
                job.submitted_at,
                job.status,
                job.ipp_job_id,
                job.error,
                upload_id,
            ),
        )
        hit = cursor.rowcount > 0
    logger.info(
        "打印刷新历史记录：upload_id=%s filename=%s status=%s 命中=%s",
        upload_id, job.filename, job.status, hit,
    )
    return hit


def list_jobs(db_path: Path, limit: int = 50) -> list[JobOut]:
    """按 submitted_at 倒序返回最近 limit 条历史记录（同刻按 id 兜底，最新在最前）。"""
    init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY submitted_at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [JobOut(**dict(row)) for row in rows]
