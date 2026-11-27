# app/services/cleanup.py
"""暂存文件超期自动清理：mtime 超过 30 天的上传暂存文件删除。"""
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

STALE_AFTER_DAYS = 30
CHECK_INTERVAL_SECONDS = 24 * 3600


def cleanup_stale_uploads(uploads_dir: Path, *, now: float | None = None) -> int:
    """删除 mtime 早于 STALE_AFTER_DAYS 天前的暂存文件，返回删除数量。

    目录不存在时返回 0（幂等）；子目录不动，只处理普通文件。
    """
    if not uploads_dir.is_dir():
        return 0
    cutoff = (now if now is not None else time.time()) - STALE_AFTER_DAYS * 86400
    removed = 0
    for entry in uploads_dir.iterdir():
        if not entry.is_file():
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
                removed += 1
        except OSError as exc:
            logger.warning("清理暂存文件失败：%s（%s）", entry, exc)
    if removed:
        logger.info(
            "已清理 %d 个超过 %d 天的暂存文件（%s）", removed, STALE_AFTER_DAYS, uploads_dir
        )
    return removed
