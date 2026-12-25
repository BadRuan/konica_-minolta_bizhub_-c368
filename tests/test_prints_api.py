# tests/test_prints_api.py
"""打印提交 API 测试：写历史、非法页码范围、IPP 失败降级 LPR。"""

from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, DecodedStreamObject

from app.config import settings
from app.main import app
from app.services.ipp_client import IppError, IppClient


def _make_pdf(path: Path, pages: int = 1) -> Path:
    """生成指定页数、带真实路径内容的 PDF。"""
    writer = PdfWriter()
    for _ in range(pages):
        page = writer.add_blank_page(width=200, height=200)
        stream = DecodedStreamObject()
        stream.set_data(b"17 11 m 163 29 l 41 83 l S")
        page.replace_contents(stream)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _upload(client: TestClient, tmp_path: Path, filename: str = "报告.pdf", pages: int = 1) -> dict:
    """上传一个多页空白 PDF，返回响应体。"""
    pdf = _make_pdf(tmp_path / "src.pdf", pages=pages)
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
    # 抽页派生文件（.range.pdf）提交后即清，只留上传原件
    uploads = tmp_path / "uploads"
    assert list(uploads.glob(f"{up['upload_id']}.range.pdf")) == []
    assert list(uploads.glob(f"{up['upload_id']}_fit.pdf")) == []


def test_print_defaults_to_duplex_long_edge(tmp_path, monkeypatch):
    """不传 sides 时，后端默认按双面长边提交并写入历史。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    captured: dict[str, object] = {}

    def _capture_job(self, pdf_bytes, job_name, *, copies, sides, media):
        captured.update(copies=copies, sides=sides, media=media)
        return 43

    monkeypatch.setattr(IppClient, "print_job", _capture_job)

    r = client.post("/api/prints", json={"upload_id": up["upload_id"]})
    assert r.status_code == 200
    assert r.json()["status"] == "submitted"
    assert captured["sides"] == "two-sided-long-edge"
    items = client.get("/api/history").json()["items"]
    assert items[0]["duplex"] == "双面-长边"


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
    # 不写打印记录；历史仅剩上传时的「未打印」条目
    assert [i["status"] for i in items] == ["pending"]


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


def _capture_print(monkeypatch) -> list:
    """monkeypatch 掉 Print-Job，捕获每次提交的 pdf 字节。"""
    captured: list = []

    def _capture(self, pdf_bytes, *a, **k):
        captured.append(pdf_bytes)
        return 42

    monkeypatch.setattr(IppClient, "print_job", _capture)
    return captured


@pytest.mark.parametrize("extra", [{}, {"scale_percent": 100}])
def test_scale_percent_100_normalizes_to_media(tmp_path, monkeypatch, extra):
    """缺省/显式 100%：页面尺寸仍归一到所选纸张（200×200 → A4），无 *_scaled* 文件。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    captured = _capture_print(monkeypatch)

    r = client.post("/api/prints", json={"upload_id": up["upload_id"], **extra})
    assert r.status_code == 200

    box = PdfReader(BytesIO(captured[0])).pages[0].mediabox
    assert float(box.width) == 595.28
    assert float(box.height) == 841.89
    assert list((tmp_path / "uploads").glob("*_scaled*.pdf")) == []


def test_a4_page_submitted_unchanged(tmp_path, monkeypatch):
    """页面已是 A4 且 100%：no-op，提交原文件字节、不产生归一化文件。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    # 直接构造 A4 尺寸的上传文件
    pdf = tmp_path / "a4.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=595.28, height=841.89)
    with pdf.open("wb") as fh:
        writer.write(fh)
    r = client.post(
        "/api/uploads",
        files={"file": ("a4.pdf", pdf.read_bytes(), "application/pdf")},
    )
    up = r.json()
    captured = _capture_print(monkeypatch)

    r = client.post("/api/prints", json={"upload_id": up["upload_id"]})
    assert r.status_code == 200

    original = (tmp_path / "uploads" / f"{up['upload_id']}.pdf").read_bytes()
    assert captured == [original]
    assert list((tmp_path / "uploads").glob("*_fit.pdf")) == []


def test_scale_percent_out_of_range_400_no_history(tmp_path, monkeypatch):
    """缩放比例越界 → 400 中文错误、不提交打印、不写历史。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    captured = _capture_print(monkeypatch)

    for bad in (500, 5):
        r = client.post("/api/prints", json={
            "upload_id": up["upload_id"],
            "scale_percent": bad,
        })
        assert r.status_code == 400
        detail = r.json()["detail"]
        assert "缩放" in detail          # 中文错误
        assert str(bad) in detail        # 点名越界值
    assert captured == []                # 绝不触发打印
    assert [i["status"] for i in client.get("/api/history").json()["items"]] == ["pending"]


def test_copies_over_999_400_no_history(tmp_path, monkeypatch):
    """份数超过上限 999 → 400 中文错误、不提交打印、不写历史（防手滑出纸）。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    captured = _capture_print(monkeypatch)

    for bad in (1000, 10**9):
        r = client.post("/api/prints", json={
            "upload_id": up["upload_id"],
            "copies": bad,
        })
        assert r.status_code == 400
        detail = r.json()["detail"]
        assert "份数" in detail            # 中文错误
        assert str(bad) in detail          # 点名越界值
    assert captured == []                  # 绝不触发打印
    assert [i["status"] for i in client.get("/api/history").json()["items"]] == ["pending"]


def test_scale_percent_scales_submission(tmp_path, monkeypatch):
    """scale_percent=50：提交归一化+缩放后的 PDF（内容 0.5 倍、框为 A4），原文件不动。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)       # 1 页 200x200 空白页
    captured = _capture_print(monkeypatch)

    r = client.post("/api/prints", json={
        "upload_id": up["upload_id"],
        "scale_percent": 50,
    })
    assert r.status_code == 200
    assert len(captured) == 1

    # 提交的字节：框归一到 A4（不外泄缩放），内容按 0.5 缩放
    reader = PdfReader(BytesIO(captured[0]))
    box = reader.pages[0].mediabox
    assert float(box.width) == 595.28
    assert float(box.height) == 841.89

    uploads = tmp_path / "uploads"
    # 派生归一化文件用完即清（不随原件堆积），只保留上传原件
    assert list(uploads.glob(f"{up['upload_id']}_fit.pdf")) == []
    # 原文件不被覆盖：仍为 200x200
    original_box = PdfReader(str(uploads / f"{up['upload_id']}.pdf")).pages[0].mediabox
    assert float(original_box.width) == 200.0
    assert float(original_box.height) == 200.0


def test_prints_update_same_row(tmp_path, monkeypatch):
    """同一 upload_id 二次打印只刷新同一条记录：不新增行，参数取最新。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    monkeypatch.setattr(IppClient, "print_job", lambda self, *a, **k: 42)

    r1 = client.post("/api/prints", json={
        "upload_id": up["upload_id"], "filename": "第一次.pdf", "copies": 1,
    })
    assert r1.status_code == 200
    r2 = client.post("/api/prints", json={
        "upload_id": up["upload_id"], "filename": "第二次.pdf",
        "copies": 3, "sides": "two-sided-long-edge",
    })
    assert r2.status_code == 200

    items = client.get("/api/history").json()["items"]
    assert len(items) == 1                  # 不新增行
    item = items[0]
    assert item["filename"] == "第二次.pdf"  # 最新参数为准
    assert item["copies"] == 3
    assert item["duplex"] == "双面-长边"
    assert item["status"] == "submitted"
    assert item["upload_id"] == up["upload_id"]


def test_prints_insert_compat(tmp_path, monkeypatch):
    """jobs 里找不到该 upload_id 记录（存量库）→ 回退老行为插入新行。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    # 模拟存量库：上传文件在，但 jobs 里没有该 upload_id 的记录
    import sqlite3

    from app.repository.jobs import default_db_path, init_db

    init_db(default_db_path())
    with sqlite3.connect(default_db_path()) as conn:
        conn.execute("DELETE FROM jobs")
    monkeypatch.setattr(IppClient, "print_job", lambda self, *a, **k: 42)

    r = client.post("/api/prints", json={"upload_id": up["upload_id"]})
    assert r.status_code == 200
    items = client.get("/api/history").json()["items"]
    assert len(items) == 1                  # 回退 insert：照常新增一行
    assert items[0]["upload_id"] == up["upload_id"]
    assert items[0]["status"] == "submitted"


def test_prints_test_api(tmp_path, monkeypatch):
    """POST /api/prints/test：mock 提交成功 → 历史出现「打印测试页」记录（upload_id=NULL）。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    monkeypatch.setattr(IppClient, "print_job", lambda self, *a, **k: 42)

    r = client.post("/api/prints/test", json={"sides": "one-sided"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "submitted"
    assert body["job_id"] == 42

    items = client.get("/api/history").json()["items"]
    assert len(items) == 1
    assert items[0]["filename"] == "打印测试页（单面）"
    assert items[0]["status"] == "submitted"
    assert items[0]["upload_id"] is None

    # 双面测试页：每次新插一条记录
    r = client.post("/api/prints/test", json={"sides": "two-sided-long-edge"})
    assert r.status_code == 200
    items = client.get("/api/history").json()["items"]
    assert len(items) == 2
    assert items[0]["filename"] == "打印测试页（双面）"


def test_prints_test_api_invalid_sides_400(tmp_path, monkeypatch):
    """sides 非法（含打印接口才支持的双面-短边）→ 400。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    for bad in ("two-sided-short-edge", "abc", ""):
        r = client.post("/api/prints/test", json={"sides": bad})
        assert r.status_code == 400, f"sides={bad!r} 应被拒绝"


# —— 逐页内容旋转：API 契约（2026-11-30 打印内容旋转 v2）——


def _content_ctm(page) -> tuple[float, ...]:
    """读取实际提交 PDF 页面内容流的第一个 CTM。"""
    stream = ContentStream(page.get_contents(), page.pdf)
    for operands, operator in stream.operations:
        if operator == b"cm":
            return tuple(float(value) for value in operands)
    raise AssertionError("页面内容流缺少 cm 变换")


def _assert_fixed_a4_page(page) -> None:
    assert page.rotation == 0
    assert float(page.mediabox.width) == pytest.approx(595.28, abs=0.01)
    assert float(page.mediabox.height) == pytest.approx(841.89, abs=0.01)


def test_print_page_rotations_per_page(tmp_path, monkeypatch):
    """page_rotations 只旋转第 2 页内容；实际 IPP 字节全为固定 A4、/Rotate=0。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path, pages=3)
    captured = _capture_print(monkeypatch)

    r = client.post("/api/prints", json={
        "upload_id": up["upload_id"],
        "page_rotations": {"2": 90},
    })
    assert r.status_code == 200
    reader = PdfReader(BytesIO(captured[0]))
    for page in reader.pages:
        _assert_fixed_a4_page(page)
    first, second, third = [_content_ctm(page) for page in reader.pages]
    assert first[0] > 0 and first[3] > 0
    assert second[0] == pytest.approx(0, abs=1e-6)
    assert second[3] == pytest.approx(0, abs=1e-6)
    assert second[1] < 0 and second[2] > 0
    assert third[0] > 0 and third[3] > 0


def test_print_page_rotations_use_original_page_numbers(tmp_path, monkeypatch):
    """page_range=2-3 时键 3 仍指原文件第 3 页，而非抽取后的第 1 页。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path, pages=3)
    captured = _capture_print(monkeypatch)

    r = client.post("/api/prints", json={
        "upload_id": up["upload_id"],
        "page_range": "2-3",
        "page_rotations": {"3": 90},
    })
    assert r.status_code == 200
    reader = PdfReader(BytesIO(captured[0]))
    assert len(reader.pages) == 2
    for page in reader.pages:
        _assert_fixed_a4_page(page)
    first, second = [_content_ctm(page) for page in reader.pages]
    assert first[0] > 0 and first[3] > 0
    assert second[0] == pytest.approx(0, abs=1e-6)
    assert second[3] == pytest.approx(0, abs=1e-6)
    assert second[1] < 0 and second[2] > 0


def test_print_page_rotations_invalid_key_400(tmp_path, monkeypatch):
    """旋转键非正整数（0/-1/垃圾）→ 400 中文错误、不提交打印、不写历史。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    captured = _capture_print(monkeypatch)

    for bad in ("0", "-1", "abc"):
        r = client.post("/api/prints", json={
            "upload_id": up["upload_id"],
            "page_rotations": {bad: 90},
        })
        assert r.status_code == 400, f"页码 {bad!r} 应被拒绝"
        detail = r.json()["detail"]
        assert "旋转" in detail          # 中文错误
        assert bad in detail             # 点名非法键
    assert captured == []                # 绝不触发打印
    assert [i["status"] for i in client.get("/api/history").json()["items"]] == ["pending"]


def test_print_page_rotations_invalid_value_400(tmp_path, monkeypatch):
    """旋转值非 0/90/180/270（含垃圾）→ 400 中文错误、不提交打印、不写历史。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    captured = _capture_print(monkeypatch)

    for bad in (45, -90, 360, "abc"):
        r = client.post("/api/prints", json={
            "upload_id": up["upload_id"],
            "page_rotations": {"1": bad},
        })
        assert r.status_code == 400, f"角度 {bad!r} 应被拒绝"
        detail = r.json()["detail"]
        assert "旋转" in detail
        assert str(bad) in detail
    assert captured == []
    assert [i["status"] for i in client.get("/api/history").json()["items"]] == ["pending"]


def test_prints_test_ignores_page_rotations(tmp_path, monkeypatch):
    """测试页不受旋转影响：/api/prints/test 带 page_rotations 忽略该字段，不报错不旋转。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    captured = _capture_print(monkeypatch)

    r = client.post("/api/prints/test", json={"sides": "one-sided", "page_rotations": {"1": 90}})
    assert r.status_code == 200
    reader = PdfReader(BytesIO(captured[0]))
    assert [p.rotation for p in reader.pages] == [0]


# —— IPP 失败 → 新 IP 重试一次 → LPR（2026-12-18，只增用例，既有断言未改）——

from app.services.discovery import PrinterLocation  # noqa: E402  （追加导入）

_TARGET_MAC = "00:20:6b:b6:78:54"


def _hit_location() -> PrinterLocation:
    return PrinterLocation(
        ip="10.0.0.9",
        mac=_TARGET_MAC,
        source="snmp",
        discovered_at="2026-12-18T12:00:00+08:00",
        last_scan_at="2026-12-18T12:00:00+08:00",
        last_scan_ok=True,
        last_scan_error=None,
    )


class _IpChangeDiscovery:
    """打印失败触发 refresh 后 IP 从配置地址变为发现地址。"""

    def __init__(self) -> None:
        self.refresh_calls = 0

    def ipp_uri(self) -> str:
        return (
            f"ipp://{_hit_location().ip}:631"
            if self.refresh_calls
            else settings.printer_uri
        )

    def lpr_host(self) -> str:
        return _hit_location().ip if self.refresh_calls else settings.lpr_host

    def refresh(self) -> PrinterLocation:
        self.refresh_calls += 1
        return _hit_location()


def test_ipp_failure_retries_with_new_ip_before_lpr(tmp_path, monkeypatch):
    """IPP 失败 + 发现新 IP → 用新 IP 重试一次并成功，不降级 LPR。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    attempts: list[str] = []

    def _fake_print(self, pdf_bytes, *a, **k):
        attempts.append(self.uri)
        if len(attempts) == 1:
            raise IppError("首次被拒")
        return 42

    monkeypatch.setattr(IppClient, "print_job", _fake_print)
    service = _IpChangeDiscovery()
    monkeypatch.setattr("app.api.prints.get_discovery", lambda: service)
    lpr_calls: list[tuple] = []
    monkeypatch.setattr(
        "app.services.lpr_client.submit", lambda *args: lpr_calls.append(args)
    )

    r = client.post("/api/prints", json={"upload_id": up["upload_id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "submitted"
    assert body["job_id"] == 42
    assert attempts == ["ipp://192.168.10.86:631", "ipp://10.0.0.9:631"]
    assert lpr_calls == []


def test_ipp_retry_still_failing_falls_back_to_lpr(tmp_path, monkeypatch):
    """新 IP 重试仍失败 → 只降级一次 LPR，并记 submitted（历史语义不变）。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    client = TestClient(app)
    up = _upload(client, tmp_path)
    attempts: list[str] = []

    def _always_fail(self, pdf_bytes, *a, **k):
        attempts.append(self.uri)
        raise IppError("打印机拒绝")

    monkeypatch.setattr(IppClient, "print_job", _always_fail)
    service = _IpChangeDiscovery()
    monkeypatch.setattr("app.api.prints.get_discovery", lambda: service)
    lpr_calls: list[tuple] = []

    def _fake_lpr(host, port, pdf_bytes, job_name):
        lpr_calls.append((host, port, job_name))

    monkeypatch.setattr("app.services.lpr_client.submit", _fake_lpr)

    r = client.post("/api/prints", json={"upload_id": up["upload_id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "submitted"
    assert len(attempts) == 2
    assert len(lpr_calls) == 1
    assert lpr_calls[0][0] == "10.0.0.9"
    items = client.get("/api/history").json()["items"]
    assert items[0]["status"] == "submitted"
