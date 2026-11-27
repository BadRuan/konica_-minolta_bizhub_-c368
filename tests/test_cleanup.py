# tests/test_cleanup.py
"""暂存文件超期自动清理（TDD RED→GREEN）。"""
import asyncio
import os
import time
from pathlib import Path


def _make_file(path: Path, age_days: float) -> Path:
    path.write_bytes(b"x")
    ts = time.time() - age_days * 86400
    os.utime(path, (ts, ts))
    return path


def test_cleanup_removes_stale_keeps_recent(tmp_path: Path) -> None:
    from app.services.cleanup import cleanup_stale_uploads

    old = _make_file(tmp_path / "old.pdf", 31)
    fresh = _make_file(tmp_path / "fresh.pdf", 29)
    removed = cleanup_stale_uploads(tmp_path)
    assert removed == 1
    assert not old.exists()
    assert fresh.exists()


def test_cleanup_missing_dir_is_noop(tmp_path: Path) -> None:
    from app.services.cleanup import cleanup_stale_uploads

    assert cleanup_stale_uploads(tmp_path / "nope") == 0


def test_cleanup_ignores_subdirectories(tmp_path: Path) -> None:
    from app.services.cleanup import cleanup_stale_uploads

    sub = tmp_path / "sub"
    sub.mkdir()
    os.utime(sub, (time.time() - 90 * 86400,) * 2)
    assert cleanup_stale_uploads(tmp_path) == 0
    assert sub.exists()


def test_lifespan_runs_cleanup_on_startup(tmp_path: Path, monkeypatch) -> None:
    """启动 lifespan 即清理超期暂存（数据目录指向临时目录）。"""
    import app.config as config

    monkeypatch.setattr(config.settings, "data_dir", tmp_path)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    old = _make_file(uploads / "stale.docx", 40)
    fresh = _make_file(uploads / "keep.pdf", 1)

    from app.main import app, lifespan

    async def _run() -> None:
        async with lifespan(app):
            pass

    asyncio.run(_run())
    assert not old.exists()
    assert fresh.exists()
