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


def list_jobs(
    db_path: Path,
    *,
    limit: int = 50,
    offset: int = 0,
    status: str | None = None,
    keyword: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> tuple[list[JobOut], int]:
    """按条件分页查询历史：返回 (倒序条目, 过滤后总数)。

    keyword 对 filename 做字面模糊匹配（% _ \\ 转义为字面量）；
    date_from/date_to 为 ISO 日期字符串，与 submitted_at 的日期部分比较，含端点。
    """
    init_db(db_path)
    where: list[str] = []
    params: list[object] = []
    if status:
        where.append("status = ?")
        params.append(status)
    if keyword:
        # 转义 LIKE 通配符，用户输入按字面匹配
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("filename LIKE ? ESCAPE '\\'")
        params.append(f"%{escaped}%")
    if date_from:
        where.append("substr(submitted_at, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        where.append("substr(submitted_at, 1, 10) <= ?")
        params.append(date_to)
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        total = conn.execute(f"SELECT COUNT(*) FROM jobs{cond}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM jobs{cond} ORDER BY submitted_at DESC, id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return [JobOut(**dict(row)) for row in rows], total
