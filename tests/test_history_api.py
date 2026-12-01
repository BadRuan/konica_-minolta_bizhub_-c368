"""历史记录仓储与 API 测试：插入/倒序查询、history 接口、client_ip 取值。"""

from starlette.requests import Request

from app.config import settings
from app.main import app
from app.models import JobCreate
from app.repository.jobs import default_db_path, insert_job, list_jobs
from fastapi.testclient import TestClient


def _job(filename: str, submitted_at: str, status: str = "submitted") -> JobCreate:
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
        status=status,
        ipp_job_id=None,
        error=None,
    )


def test_insert_and_list_order(tmp_path):
    db = tmp_path / "print_server.db"
    for i in range(3):
        insert_job(db, _job(f"doc-{i}.pdf", f"2026-11-26T10:0{i}:00+08:00"))
    items, _ = list_jobs(db)
    assert len(items) == 3
    # 倒序返回：最新插入的在最前
    assert [item.filename for item in items] == ["doc-2.pdf", "doc-1.pdf", "doc-0.pdf"]
    assert items[0].id > items[-1].id
    # limit 生效
    limited, _ = list_jobs(db, limit=2)
    assert len(limited) == 2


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
    # limit 查询参数（边界内生效）
    r2 = client.get("/api/history?limit=1")
    assert r2.status_code == 200
    assert len(r2.json()["items"]) == 1


def test_history_api_limit_out_of_range_422(tmp_path, monkeypatch):
    """limit 越界（0 / 负数 / 超上限）→ 422；负数尤其不能让 SQLite LIMIT -1 拉全表。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    insert_job(default_db_path(), _job("报表.pdf", "2026-11-26T09:00:00+08:00"))
    client = TestClient(app)
    for bad in ("-1", "0", "501"):
        r = client.get(f"/api/history?limit={bad}")
        assert r.status_code == 422, f"limit={bad} 应被拒绝"
        assert "limit" in str(r.json()["detail"])


def test_list_jobs_orders_by_submitted_at_desc(tmp_path):
    """按 submitted_at 倒序返回：先插入时间更晚的记录也排最前（前端序号 1 = 最新）。"""
    db = tmp_path / "print_server.db"
    # 乱序插入：时间更晚的先入库（id 更小），时间更晚者必须仍排第一
    insert_job(db, _job("late.pdf", "2026-11-26T11:00:00+08:00"))
    insert_job(db, _job("early.pdf", "2026-11-26T10:00:00+08:00"))
    items, _ = list_jobs(db)
    assert [item.filename for item in items] == ["late.pdf", "early.pdf"]
    assert items[0].submitted_at == "2026-11-26T11:00:00+08:00"  # 序号 1 为最新


def test_history_api_newest_first(tmp_path, monkeypatch):
    """API 返回顺序：submitted_at 最新的在 items[0]（前端据此标序号 1）。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    db = default_db_path()
    insert_job(db, _job("late.pdf", "2026-11-26T11:00:00+08:00"))
    insert_job(db, _job("early.pdf", "2026-11-26T10:00:00+08:00"))
    items = TestClient(app).get("/api/history").json()["items"]
    assert [item["filename"] for item in items] == ["late.pdf", "early.pdf"]


def _ip_request(
    headers: list[tuple[bytes, bytes]],
    client: tuple[str, int] = ("192.168.10.50", 12345),
) -> Request:
    """构造带指定转发头与直连地址的 ASGI Request。"""
    return Request({"type": "http", "headers": headers, "client": client})


def test_client_ip_prefers_x_real_ip_set_by_proxy():
    """nginx 用 $remote_addr 设置的 X-Real-IP 是真实客户端 IP，优先采用。"""
    from app.api.history import get_client_ip

    req = _ip_request([
        (b"x-real-ip", b"192.168.10.233"),
        (b"x-forwarded-for", b"8.8.8.8, 192.168.10.233"),
    ])
    assert get_client_ip(req) == "192.168.10.233"


def test_client_ip_xff_takes_rightmost_untrusted_hop():
    """多级 XFF：从右往左取第一个非可信 IP，而非最左客户端可伪造值。"""
    from app.api.history import get_client_ip

    req = _ip_request([(b"x-forwarded-for", b"1.1.1.1, 192.168.10.247, 169.254.1.2")])
    assert get_client_ip(req) == "192.168.10.247"


def test_client_ip_ignores_spoofed_first_xff_hop():
    """客户端伪造 XFF 最左值不生效：取 nginx 追加在右侧的真实地址。"""
    from app.api.history import get_client_ip

    req = _ip_request([(b"x-forwarded-for", b"6.6.6.6, 192.168.10.240")])
    assert get_client_ip(req) == "192.168.10.240"


def test_client_ip_skips_container_gateway_hop():
    """XFF 最右是 pasta 网关（链路本地）时跳过，取更左的真实客户端 IP。"""
    from app.api.history import get_client_ip

    req = _ip_request([(b"x-forwarded-for", b"192.168.10.169, 169.254.1.2")])
    assert get_client_ip(req) == "192.168.10.169"


def test_client_ip_no_forwarded_headers_falls_back_to_direct():
    """无 X-Real-IP / XFF 时回退直连对端地址。"""
    from app.api.history import get_client_ip

    req = _ip_request([], client=("192.168.1.7", 12345))
    assert get_client_ip(req) == "192.168.1.7"


def test_client_ip_filters_all_container_gateway_sources():
    """X-Real-IP、XFF、直连地址全是网关 IP 时拒绝落库，避免记录容器内网 IP。"""
    from app.api.history import get_client_ip

    req = _ip_request(
        [(b"x-real-ip", b"169.254.1.2"), (b"x-forwarded-for", b"169.254.1.2")],
        client=("169.254.1.2", 12345),
    )
    assert get_client_ip(req) == ""


def test_client_ip_ignores_malformed_forwarded_value():
    """XFF 中的非 IP 文本不可落库，回退到可信直连地址。"""
    from app.api.history import get_client_ip

    req = _ip_request([(b"x-forwarded-for", b"not-an-ip")], client=("192.168.1.9", 1234))
    assert get_client_ip(req) == "192.168.1.9"


def test_client_ip_direct():
    """无转发头时保留直连地址（TestClient 的直连 host 为非 IP 文本）。"""
    scope = {"type": "http", "headers": [], "client": ("testclient", 12345)}
    from app.api.history import get_client_ip

    assert get_client_ip(Request(scope)) == "testclient"


def test_history_filter(tmp_path, monkeypatch):
    """关键字/状态/日期筛选与分页：items 为当前页、total 为过滤后总数；不传新参数结构不变。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    db = default_db_path()
    records = [
        ("合同-采购.pdf", "submitted", "2026-11-24T09:00:00+08:00"),
        ("合同-销售.pdf", "failed", "2026-11-25T10:00:00+08:00"),
        ("发票.pdf", "pending", "2026-11-25T12:00:00+08:00"),
        ("合同-补充.pdf", "submitted", "2026-11-26T08:00:00+08:00"),
        ("报告.pdf", "submitted", "2026-11-27T09:00:00+08:00"),
    ]
    for name, status, ts in records:
        insert_job(db, _job(name, ts, status=status))
    client = TestClient(app)

    # 不传新参数：items 保留旧结构，新增 total
    body = client.get("/api/history").json()
    assert set(body) == {"items", "total"}
    assert body["total"] == 5
    assert len(body["items"]) == 5

    # 关键字：filename 模糊匹配
    body = client.get("/api/history?keyword=合同").json()
    assert body["total"] == 3
    assert all("合同" in i["filename"] for i in body["items"])

    # 状态过滤
    body = client.get("/api/history?status=failed").json()
    assert body["total"] == 1
    assert body["items"][0]["filename"] == "合同-销售.pdf"

    # 日期区间（含端点）：11-25 两条 + 11-26 一条
    body = client.get("/api/history?date_from=2026-11-25&date_to=2026-11-26").json()
    assert body["total"] == 3
    assert [i["filename"] for i in body["items"]] == [
        "合同-补充.pdf", "发票.pdf", "合同-销售.pdf",
    ]

    # 分页：offset=2&limit=2 取第 3、4 条，total 仍是过滤后总数
    body = client.get("/api/history?limit=2&offset=2").json()
    assert body["total"] == 5
    assert len(body["items"]) == 2
    assert body["items"][0]["filename"] == "发票.pdf"
