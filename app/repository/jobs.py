# app/repository/jobs.py
"""打印历史的 SQLite 仓储：建表、插入、按提交时间倒序查询。"""

import logging
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from app.config import settings
from app.models import JobCreate, JobOut
from app.services.pdf_utils import PageRangeError, parse_page_range

logger = logging.getLogger(__name__)

# 本进程已确认迁移完成的库路径：热路径（每条读写 SQL 前）不再重复建表/抢写锁
_initialized: set[Path] = set()
_init_lock = threading.Lock()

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
    upload_id TEXT,
    sheets INTEGER NOT NULL DEFAULT 0
)
"""


def default_db_path() -> Path:
    """当前配置下的历史库文件路径。"""
    return settings.data_dir / "print_server.db"


def _range_page_count(page_range: str) -> int:
    """估算 page_range 覆盖的页数（仅存量回填用，复用正式解析器）；空范围与异常按 1 页。"""
    text = page_range.strip()
    if not text:
        return 1
    nums = [int(n) for n in re.findall(r"\d+", text)]
    if not nums:
        return 1
    try:
        # 上界取表达式里出现过的最大页码；开区间「4-」因此收敛为 1 页（原 PDF 已不可考）
        return len(parse_page_range(text, max(nums)))
    except PageRangeError:
        return 1


def _backfill_sheets(conn: sqlite3.Connection) -> None:
    """存量回填 sheets：仅 status='submitted' AND sheets=0 的行；已写入值不覆盖。

    页数=page_range 非空按范围页数、空按 1；sheets=ceil(页数/(双面?2:1))×copies。
    """
    rows = conn.execute(
        "SELECT id, page_range, copies, duplex FROM jobs"
        " WHERE status='submitted' AND sheets=0"
    ).fetchall()
    for job_id, page_range, copies, duplex in rows:
        pages = _range_page_count(page_range or "")
        per_sheet = 2 if "双面" in (duplex or "") else 1
        sheets = -(-pages // per_sheet) * copies
        conn.execute("UPDATE jobs SET sheets=? WHERE id=?", (sheets, job_id))
    if rows:
        logger.info("存量记录 sheets 回填完成：%s 行", len(rows))


def _backup_before_migration(db_path: Path) -> None:
    """迁移前用独立连接把存量快照写进 ``<db>.bak``；已存在则不覆盖，保留最初快照。

    独立连接读到的是已提交数据（迁移 DDL 尚未提交），故快照即迁移前状态；
    不能用持有写锁的迁移连接做 backup，否则 SQLite 会等待自身读锁而死锁。
    """
    backup_path = db_path.with_name(db_path.name + ".bak")
    if backup_path.exists():
        return
    with sqlite3.connect(db_path) as src, sqlite3.connect(backup_path) as dst:
        src.backup(dst)
    logger.info("迁移前快照已生成：%s", backup_path)


def init_db(db_path: Path) -> None:
    """确保历史库存在（幂等；WAL 模式）；存量库自动补 upload_id / sheets 列，老数据保留。

    并发启动时 SQLite 的 ``database is locked`` 可能来自事务升级死锁检测（不走
    busy_timeout），此处做有限重试；迁移整体回滚可安全重入。

    迁移成功后按库路径进程内记忆，后续调用直接短路，避免每次读写都跑
    BEGIN IMMEDIATE 写事务与存量回填扫描；库文件被移除时自动重新初始化。
    """
    db_path = Path(db_path)
    # 快路径：已初始化且库文件仍在 → 直接返回
    if db_path in _initialized and db_path.is_file():
        return
    with _init_lock:
        if db_path in _initialized and db_path.is_file():
            return
        db_path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(4):
            try:
                _init_db_once(db_path)
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 3:
                    raise
                time.sleep(0.05 * (attempt + 1))
        _initialized.add(db_path)


def _init_db_once(db_path: Path) -> None:
    """单次迁移事务：BEGIN IMMEDIATE 串行化并发启动，迁移前落 .bak 快照。"""
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(_SCHEMA)
        cols = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
        need_upload = "upload_id" not in cols
        need_sheets = "sheets" not in cols
        if need_upload or need_sheets:
            _backup_before_migration(db_path)
        if need_upload:
            conn.execute("ALTER TABLE jobs ADD COLUMN upload_id TEXT")
        if need_sheets:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN sheets INTEGER NOT NULL DEFAULT 0"
            )
        _backfill_sheets(conn)
    # with 块正常退出提交事务，异常退出回滚事务


def insert_job(db_path: Path, job: JobCreate) -> int:
    """插入一条历史记录，返回自增 id。"""
    init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute(
            "INSERT INTO jobs (filename, client_ip, printer, copies, duplex,"
            " paper_size, page_range, submitted_at, status, ipp_job_id, error, upload_id, sheets)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                job.sheets,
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
            " paper_size=?, page_range=?, submitted_at=?, status=?, ipp_job_id=?, error=?,"
            " sheets=?"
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
                job.sheets,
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


def job_stats(db_path: Path) -> tuple[int, int, int]:
    """运行统计：(打印次数, 用纸张数, 服务设备数)。

    打印/用纸仅统计 status='submitted'；设备数 = 全部记录的 COUNT(DISTINCT client_ip)
    （含 pending/failed，上传过即算被服务）。
    """
    init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(sheets), 0) FROM jobs WHERE status='submitted'"
        ).fetchone()
        device_count = conn.execute(
            "SELECT COUNT(DISTINCT client_ip) FROM jobs"
        ).fetchone()[0]
    return int(row[0]), int(row[1]), int(device_count)
