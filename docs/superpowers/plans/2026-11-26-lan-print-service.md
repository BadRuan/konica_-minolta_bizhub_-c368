# 局域网 Web 打印服务 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在局域网部署一个 Web 打印服务：浏览器上传常见文件、按页码范围预览、设置份数/单双面/纸张后打印到 KONICA MINOLTA bizhub C368，并展示打印机状态与持久化历史记录。

**Architecture:** FastAPI 单体（api → services → repository 三层）；IPP 直连打印机（631 端口）查状态与提交作业，LPR（515）兜底；LibreOffice/Pillow 统一转 PDF，预览与打印同一份 PDF；SQLite 持久化到数据目录；无构建链静态前端 + pdf.js。

**Tech Stack:** Python 3.13、FastAPI、uvicorn、pydantic-settings、pypdf、Pillow、pytest；LibreOffice（容器内）；pdf.js（构建镜像时下载）；podman 部署。

**Spec:** `docs/superpowers/specs/2026-11-26-lan-print-service-design.md`（本计划的每个论据都来自该设计文档，执行者需同时阅读）

## Global Constraints

- 打印机：`KONICA MINOLTA bizhub C368`，IPP `ipp://192.168.10.86:631`，LPR `192.168.10.86:515`（均实测可达；只允许只读 IPP 探测，**禁止发送真实打印任务**，Print-Job 代码只写不跑）。
- Web 服务端口 `8088`；数据目录默认 `/data`，宿主机映射 `/home/ruanfumin/docker/print_server`。
- 历史记录字段必须含：filename、client_ip、printer、copies、duplex、paper_size、page_range、submitted_at（ISO 8601 本地时区）。
- 支持格式白名单：png、jpg、jpeg、gif、doc、docx、xls、xlsx、pdf（扩展名小写比较）。
- 纸张：默认 A4（`iso_a4_210x297mm`），支持 A3（`iso_a3_297x420mm`）；双面选项：`one-sided` / `two-sided-long-edge` / `two-sided-short-edge`。
- 无用户认证（设计 §1.1 决策 2）；前端按页码范围过滤预览（决策 1）；不发真实打印（决策 3）。
- 配置全部走环境变量/pydantic-settings，禁止硬编码打印机地址以外的魔法值；异常用业务异常 + 统一处理器，禁止裸 except；日志用 logging。
- 全部文档（README、本计划）用中文；commit message 用中文。
- 依赖用 uv 管理（`uv add` / `pyproject.toml` + `uv.lock`），测试用 pytest。

## Review Focus

（设计中暗示但最容易出错、且需要任务测试钉住的输入/条件）

1. **IPP 二进制编解码边界**：属性组结束标志（tag 0x03）、多值属性、name-with-language —— 最容易在真实打印机上解析失败。→ Task 2 的 codec 往返测试 + 真机只读探测测试钉住。
2. **页面范围解析**：`1-3,5`、`5-2`（反序）、超出总页数、空串 —— 静默打错页最伤。→ Task 5 的解析测试钉住（含越界抛 400 业务异常）。
3. **client_ip 取值**：无反代时直连地址、带 X-Forwarded-For 时取第一个 —— 历史记录核心字段。→ Task 6 的 API 测试钉住。
4. **上传扩展名与真实类型不符**：改后缀的文件转换失败时必须返回可读错误而不是 500。→ Task 7 的测试钉住。
5. **LibreOffice 并发/超时**：同时两次上传触发 soffice 实例冲突 —— 需串行锁 + 超时。→ Task 4 的实现说明 + Task 7 集成测试钉住。

---

### Task 1: 项目脚手架与配置

**Files:**
- Create: `pyproject.toml`（uv 生成）、`uv.lock`
- Create: `app/__init__.py`、`app/config.py`、`app/main.py`
- Create: `tests/__init__.py`、`tests/test_health.py`
- Create: `.gitignore`

**Interfaces:**
- Produces: `app.config.Settings`（字段：`printer_uri: str = "ipp://192.168.10.86:631"`、`printer_name: str = "KONICA MINOLTA bizhub C368"`、`lpr_host: str = "192.168.10.86"`、`lpr_port: int = 515`、`data_dir: Path = Path("/data")`、`host: str = "0.0.0.0"`、`port: int = 8088`、`convert_timeout: int = 120`、`max_upload_mb: int = 100`、`print_format: str = "pdf"`）、模块级单例 `settings`；`app.main.app: FastAPI`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_health.py
from fastapi.testclient import TestClient
from app.main import app

def test_health():
    client = TestClient(app)
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
```

- [ ] **Step 2: 运行确认失败**

Run: `cd /home/ruanfumin/dev_project/KONICA_MINOLTA_bizhub_C368 && uv run pytest tests/test_health.py -v`
Expected: FAIL（ModuleNotFoundError / 404）

- [ ] **Step 3: 初始化 uv 项目并实现**

`uv init --bare`（或手写 pyproject），`uv add fastapi uvicorn pydantic-settings pytest httpx`。按 Interfaces 写 `app/config.py`（BaseSettings，env 前缀为空即读同名环境变量）与 `app/main.py`（含 `/api/health` 路由）。`.gitignore` 含 `__pycache__`、`.venv`、`static/vendor/`、`*.db`。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest -v` Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "初始化项目脚手架：FastAPI + uv + 配置与健康检查"
```

### Task 2: IPP 编解码器

**Files:**
- Create: `app/services/__init__.py`、`app/services/ipp_codec.py`
- Create: `tests/test_ipp_codec.py`

**Interfaces:**
- Produces:
  - `encode_operation(op: int, request_id: int, attributes: dict[str, object]) -> bytes`（attributes 的 value 为 str/int/bool/list，按 RFC 8010 打包）
  - `decode_response(data: bytes) -> IppResponse`，`IppResponse` 为 dataclass：`status_code: int`、`request_id: int`、`attributes: dict[str, list[tuple[str, object]]]`
  - 错误 tag/类型映射常量：`TAG_END_ATTRIBUTES = 0x03`、`TAG_CHARSET = 0x47`、`TAG_NATURAL_LANGUAGE = 0x48`、`TAG_URI = 0x45`、`TAG_NAME_WITH_LANGUAGE = 0x62` 等

- [ ] **Step 1: 写失败测试**（往返 + 真实响应样例）

```python
# tests/test_ipp_codec.py
from app.services.ipp_codec import encode_operation, decode_response, IppResponse

def test_roundtrip_get_attributes():
    data = encode_operation(0x000B, 1, {
        "attributes-charset": "utf-8",
        "attributes-natural-language": "zh-cn",
        "printer-uri": "ipp://192.168.10.86:631/printers/lp",
    })
    assert data[:2] == b"\x02\x00"
    resp = decode_response(data)   # 请求包结构与响应同构，可直接解
    assert resp.request_id == 1
    assert resp.attributes["attributes-charset"][0][1] == "utf-8"
    assert resp.attributes["printer-uri"][0][1] == "ipp://192.168.10.86:631/printers/lp"

def test_decode_status_and_multi_value():
    # 构造：status=0, request_id=7, 属性 groups-supported 多值
    ...
```

（Step 1 允许实现者补全 `test_decode_status_and_multi_value` 的构造细节，但必须断言：status_code、request_id、多值属性解出 list 长度 ≥2、遇到 0x03 正确停止。）

- [ ] **Step 2: 运行确认失败** `uv run pytest tests/test_ipp_codec.py -v` Expected: FAIL

- [ ] **Step 3: 实现 `app/services/ipp_codec.py`**

纯 stdlib（struct）。要点：请求包 = 版本(2B) + op(2B) + request-id(4B) + 属性组；属性 = value-tag(1B) + name-len(2B) + name + value-len(2B) + value；组间用 0x03 分隔，末尾 0x03。解码器要能跳过 unknown tag（按 tag 家族判断长度前缀）。

- [ ] **Step 4: 运行确认通过** `uv run pytest -v` Expected: PASS

- [ ] **Step 5: Commit** `git add -A && git commit -m "实现 IPP 二进制编解码器及往返测试"`

### Task 3: IPP 客户端（状态查询 + Print-Job + 真机只读探测）

**Files:**
- Create: `app/services/ipp_client.py`
- Create: `tests/test_ipp_client.py`

**Interfaces:**
- Consumes: Task 2 的 `encode_operation` / `decode_response`
- Produces:
  - `class IppClient(uri: str, timeout: float = 5.0)`
  - `IppClient.get_attributes() -> dict[str, list[tuple[str, object]]]`（Get-Printer-Attributes, op=0x000B）
  - `IppClient.print_job(pdf_bytes: bytes, job_name: str, *, copies: int, sides: str, media: str) -> int`（返回 job-id；实现阶段不调用）
  - `parse_status(attributes) -> PrinterStatus`：`PrinterStatus` 为 dataclass（`state: str`（"idle"/"processing"/"stopped"/"unknown"）、`state_reasons: list[str]`、`media_supported: list[str]`、`sides_supported: list[str]`、`raw: dict`）
  - URI 解析辅助 `parse_ipp_uri(uri: str) -> tuple[str, int, str]`（host, port, path，默认 631）

- [ ] **Step 1: 写失败测试**

```python
# tests/test_ipp_client.py
def test_parse_ipp_uri_default_port(): ...
def test_parse_status_from_attributes():  # 用手工构造的 attributes dict
    # printer-state=3 → "idle"；printer-state-reasons 多值；sides-supported 含 two-sided-long-edge
def test_get_attributes_against_real_printer():  # 标记 read-only
    # IppClient("ipp://192.168.10.86:631").get_attributes() 解析成功且 state ∈ 已知集合
    # 网络不可达时 pytest.skip
```

- [ ] **Step 2: 运行确认失败**（真机用例此时因实现缺失而失败）`uv run pytest tests/test_ipp_client.py -v`

- [ ] **Step 3: 实现 `app/services/ipp_client.py`**

传输层为 IPP-over-HTTP：向 `printer_uri` 的 host:port 发 HTTP POST（`Content-Type: application/ipp`、`Content-Length` 精确、请求体即 IPP 字节流），响应 body 即 IPP 响应字节。原"socket 直连（非 HTTP 封装）"假设经真机探测证伪（2026-11-26 实测 C368:631 为 HTTP 服务，raw TCP 连接被对端立即关闭；IPP-over-HTTP POST 到 `/` 返回 status=0x0000、135 属性）。路径用 `parse_ipp_uri` 得出（默认 `/`）。Get-Printer-Attributes 请求带 attributes-charset/attributes-natural-language/printer-uri。`print_job` 用 op=0x0002，带 job-template 属性（copies、sides、media、job-name）+ document 用 `application/pdf`；**函数写完整但本阶段不调用**（设计 §1.1 决策 3）。真实打印仍由 README 人工验证清单执行。

- [ ] **Step 4: 运行确认通过** `uv run pytest -v` Expected: PASS（真机用例 skip 或 pass 均可，但必须展示真实响应解析结果）

- [ ] **Step 5: Commit** `git add -A && git commit -m "实现 IPP 客户端：状态查询与 Print-Job 提交（只读探测验证）"`

### Task 4: 文档转换服务

**Files:**
- Create: `app/services/converter.py`
- Create: `tests/test_converter.py`

**Interfaces:**
- Produces:
  - `convert_to_pdf(src: Path, *, settings: Settings, timeout: int) -> Path`（返回生成的 PDF 路径，放在同目录）
  - 支持逻辑：`.pdf` 直通（复制）、图片（png/jpg/jpeg/gif）用 Pillow 转 PDF、office（doc/docx/xls/xlsx）用 `soffice --headless --convert-to pdf --outdir`
  - `class ConvertError(Exception)`（业务异常，消息面向用户）
  - `convert_lock: threading.Lock`（模块级，串行化 soffice 调用）

- [ ] **Step 1: 写失败测试**

```python
# tests/test_converter.py
def test_pdf_passthrough(tmp_path): ...          # pdf 直通返回同内容副本
def test_image_to_pdf(tmp_path): ...             # Pillow 生成 1 页 PDF（页数用 pypdf 读回=1）
def test_unsupported_extension_raises(tmp_path): # ConvertError，消息含扩展名
def test_office_conversion(tmp_path):            # 生成 .docx（无则 skip：pytest.importorskip/which("soffice") 为 None 时 skip）
```

- [ ] **Step 2: 运行确认失败** `uv run pytest tests/test_converter.py -v`

- [ ] **Step 3: 实现 `app/services/converter.py`**

要点：扩展名白名单小写比较；soffice 用 `subprocess.run(..., timeout=settings.convert_timeout, capture_output=True)`，超时/非零退出抛 `ConvertError`（含 stderr 尾部）；`convert_lock` 包住 soffice 调用；不裸 except（捕获后转 `ConvertError`）。

- [ ] **Step 4: 运行确认通过** `uv run pytest -v`

- [ ] **Step 5: Commit** `git add -A && git commit -m "实现文档转换：Office/图片转 PDF 与转换锁"`

### Task 5: 页面范围解析与 PDF 抽页

**Files:**
- Create: `app/services/pdf_utils.py`
- Create: `tests/test_pdf_utils.py`

**Interfaces:**
- Produces:
  - `parse_page_range(expr: str, page_count: int) -> list[int]`（1-based 升序去重；空串→全部；`a-b`、单页、逗号分隔；越界/反序/非法格式抛 `PageRangeError`）
  - `extract_pages(pdf_in: Path, pages: list[int], pdf_out: Path) -> Path`（pypdf；pages 为全量时直通复制）
  - `class PageRangeError(ValueError)`
  - `page_count(pdf: Path) -> int`

- [ ] **Step 1: 写失败测试**（Review Focus #2 全覆盖）

```python
# tests/test_pdf_utils.py
def test_parse_empty_returns_all(): assert parse_page_range("", 5) == [1,2,3,4,5]
def test_parse_comma_and_range(): assert parse_page_range("1-3,5", 10) == [1,2,3,5]
def test_parse_out_of_range_raises(): with pytest.raises(PageRangeError): parse_page_range("1-99", 5)
def test_parse_reversed_range_raises(): with pytest.raises(PageRangeError): parse_page_range("5-2", 10)
def test_parse_garbage_raises(): with pytest.raises(PageRangeError): parse_page_range("abc", 5)
def test_extract_pages_produces_subset(tmp_path):  # 5 页 PDF 抽 [1,3] → 读回 2 页且顺序正确
def test_extract_full_is_copy(tmp_path): ...
```

- [ ] **Step 2: 运行确认失败**

- [ ] **Step 3: 实现 `app/services/pdf_utils.py`**（pypdf；解析器逐段 `int` 转换，失败统一 `PageRangeError`）

- [ ] **Step 4: 运行确认通过** `uv run pytest -v`

- [ ] **Step 5: Commit** `git add -A && git commit -m "实现页面范围解析与 PDF 抽页"`

### Task 6: 历史记录仓储与 API

**Files:**
- Create: `app/repository/__init__.py`、`app/repository/jobs.py`
- Create: `app/models.py`
- Create: `app/api/__init__.py`、`app/api/history.py`
- Modify: `app/main.py`（挂路由、启动时建表）
- Create: `tests/test_history_api.py`

**Interfaces:**
- Produces:
  - `init_db(db_path: Path) -> None`（建表 jobs，WAL）
  - `insert_job(db_path, job: JobCreate) -> int`
  - `list_jobs(db_path, limit: int = 50) -> list[JobOut]`
  - pydantic 模型：`JobCreate`（filename, client_ip, printer, copies, duplex, paper_size, page_range, submitted_at, status, ipp_job_id, error）、`JobOut`（含 id）
  - `GET /api/history?limit=50` → `{"items": [...]}`
  - `get_client_ip(request: Request) -> str`（X-Forwarded-For 首个 IP，否则 `request.client.host`）

- [ ] **Step 1: 写失败测试**（Review Focus #3）

```python
# tests/test_history_api.py
def test_insert_and_list_order(tmp_path): ...     # 插 3 条，倒序返回
def test_history_api_returns_items(tmp_path): ... # TestClient GET /api/history
def test_client_ip_xff(tmp_path):                 # 带 X-Forwarded-For: 10.0.0.9, 1.1.1.1 → "10.0.0.9"
def test_client_ip_direct(tmp_path): ...          # 无头 → "testclient"
```

- [ ] **Step 2: 运行确认失败**

- [ ] **Step 3: 实现**（测试通过 `app.main.app` 的依赖注入或 `DATA_DIR` 环境变量指向 tmp_path；统一异常处理器 `BusinessError → 400 {"detail": ...}` 也在此任务加入 `app/main.py`）

- [ ] **Step 4: 运行确认通过** `uv run pytest -v`

- [ ] **Step 5: Commit** `git add -A && git commit -m "实现历史打印任务存储与查询 API"`

### Task 7: 上传与打印 API（核心流程）

**Files:**
- Create: `app/api/uploads.py`、`app/api/prints.py`
- Modify: `app/main.py`（挂路由）
- Create: `tests/test_uploads_api.py`、`tests/test_prints_api.py`

**Interfaces:**
- Consumes: Task 4 `convert_to_pdf`/`ConvertError`、Task 5 `parse_page_range`/`extract_pages`/`PageRangeError`、Task 3 `IppClient.print_job`、Task 6 `insert_job`/`get_client_ip`
- Produces:
  - `POST /api/uploads`（multipart `file`）→ `{"upload_id": str, "filename": str, "page_count": int, "preview_url": "/api/uploads/{id}/pdf"}`
  - `GET /api/uploads/{upload_id}/pdf` → `application/pdf`（404 若不存在）
  - `POST /api/prints` body：`{upload_id, copies: int=1, sides: str="one-sided", paper_size: str="A4", page_range: str=""}` → `{"status": "submitted"|"failed", "job_id": int|None, "detail": str|None}`
  - 打印流程：抽页（有范围时）→ `IppClient.print_job` → 失败降级 `lpr_submit`（Task 8 提供，本任务先用 `try/except` 调 `app.services.lpr_client.submit`，Task 8 落地前该模块可先建 stub 并 `pytest.skip` LPR 用例）→ `insert_job` 无论成败（status 字段区分）
  - 扩展名白名单常量 `ALLOWED_EXTS: set[str]`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_uploads_api.py
def test_upload_pdf_returns_preview(tmp_path): ...      # 1 页 PDF → 200 + page_count==1 + preview_url
def test_upload_unsupported_ext_400(tmp_path): ...      # .txt → 400，detail 含 "txt"
def test_preview_404_unknown_id(tmp_path): ...
def test_print_writes_history(tmp_path, monkeypatch):   # monkeypatch IppClient.print_job → 返回 42
    # POST /api/prints → status=submitted；GET /api/history 第一条：copies/sides/paper_size/page_range/client_ip 正确
def test_print_invalid_page_range_400(tmp_path): ...    # page_range="1-99" → 400 且历史 status=failed 不新增（或新增 failed——按实现，测试钉住其一并写明）

# tests/test_prints_api.py
def test_ipph_failure_falls_back_to_lpr(tmp_path, monkeypatch):  # print_job 抛异常、lpr submit 被调用
```

- [ ] **Step 2: 运行确认失败**

- [ ] **Step 3: 实现 uploads/prints 路由**

要点：`upload_id` 用 uuid4 hex；文件存 `settings.data_dir / "uploads" / f"{upload_id}.orig"`，转换产物 `f"{upload_id}.pdf"`；上传大小上限 `settings.max_upload_mb`（413）；打印时间 `datetime.now().astimezone().isoformat(timespec="seconds")`；duplex 字段存中文（`单面`/`双面-长边`/`双面-短边`）；IPP 失败捕获转 LPR，两者都失败 status=failed 并记 error。

- [ ] **Step 4: 运行确认通过** `uv run pytest -v`

- [ ] **Step 5: Commit** `git add -A && git commit -m "实现上传预览与打印提交 API，打印结果写入历史"`

### Task 8: LPR 兜底客户端

**Files:**
- Create: `app/services/lpr_client.py`
- Create: `tests/test_lpr_client.py`

**Interfaces:**
- Consumes: 无
- Produces: `submit(host: str, port: int, pdf_bytes: bytes, job_name: str) -> None`（RFC 1179：控制文件（DF 子命令 + H/J/o/w/c/N）+ 数据文件，超时抛 `LprError`）

- [ ] **Step 1: 写失败测试**（本地起 `socketserver` 假 LPR 服务器，断言收到 `\x02` 控制文件与数据文件、job name 出现在控制流中）

- [ ] **Step 2: 运行确认失败**

- [ ] **Step 3: 实现**（替换 Task 7 中的 stub；**不连真机 515**，只对本地假服务器测）

- [ ] **Step 4: 运行确认通过** `uv run pytest -v`

- [ ] **Step 5: Commit** `git add -A && git commit -m "实现 LPR 兜底提交客户端"`

### Task 9: 打印机状态 API

**Files:**
- Create: `app/api/printer.py`
- Modify: `app/main.py`
- Create: `tests/test_printer_api.py`

**Interfaces:**
- Consumes: Task 3 `IppClient.get_attributes` / `parse_status`
- Produces: `GET /api/printer/status` → `{"name", "online": bool, "state", "state_reasons": [...], "media_supported": [...], "sides_supported": [...], "checked_at": iso}`；IPP 不可达 → `{"online": false, "error": "..."}`（HTTP 200，前端好展示）

- [ ] **Step 1: 写失败测试**：monkeypatch `IppClient.get_attributes` 正常/抛 `OSError` 两分支 + 真机只读用例（不可达则 skip）
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 运行确认通过**
- [ ] **Step 5: Commit** `git add -A && git commit -m "实现打印机状态查询 API"`

### Task 10: 前端单页（上传/预览/设置/状态/历史）

**Files:**
- Create: `static/index.html`、`static/app.js`、`static/style.css`
- Create: `tests/test_static.py`
- Modify: `app/main.py`（挂载 `/` 静态与 SPA 路由）

**Interfaces:**
- Consumes: Task 6/7/9 的全部 API
- Produces: 单页四视图（tab 切换：打印 / 打印机状态 / 历史）；预览用 pdf.js，**按页码范围过滤**（输入 `1-3,5` 后只渲染选中页，设计决策 1）；打印设置控件：份数(默认1)、单双面(默认单面，双面时长边/短边)、纸张(默认A4，A3 可选)、页面范围(默认空=全部)；历史表列：文件名、上传方 IP、打印机、份数、单双面、纸张、页面范围、时间、状态

- [ ] **Step 1: 写失败测试**：`GET /` 200 且含 `pdf.js` 与四个视图 id；`GET /static/app.js` 200
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现静态页**（原生 JS，无构建；pdf.js 从 `static/vendor/pdfjs/` 加载，Dockerfile 负责下载，本地开发时 `scripts/fetch_pdfjs.sh` 拉取并写入 .gitignore 的目录）
- [ ] **Step 4: 运行确认通过**（`uv run uvicorn app.main:app --port 8088` 手工冒烟：上传→预览→设置→提交→历史出现记录）
- [ ] **Step 5: Commit** `git add -A && git commit -m "实现前端单页：上传预览、打印设置、状态与历史视图"`

### Task 11: Dockerfile、README 与收尾验证

**Files:**
- Create: `Dockerfile`、`.dockerignore`、`scripts/fetch_pdfjs.sh`、`README.md`、`docs/superpowers/plans/` 之外的验收记录（并入 README）
- Modify: `tests/`（补充整体验证）

**Interfaces:**
- Consumes: 全部前序任务
- Produces: 可 `podman build` 的镜像；README 含部署命令、人工验证清单、API 一览

- [ ] **Step 1: 写 Dockerfile**：`python:3.13-slim` + `apt-get install libreoffice-writer libreoffice-calc fonts-noto-cjk` + `uv sync --frozen` + 构建期 `scripts/fetch_pdfjs.sh` 下载 pdf.js 到 `static/vendor/pdfjs/` + `EXPOSE 8088` + `CMD uvicorn app.main:app --host 0.0.0.0 --port 8088`
- [ ] **Step 2: 本地全量验证**

Run: `uv run pytest -v` Expected: 全绿（skip 项仅限：soffice 本地缺失、打印机不可达）
Run: `uv run uvicorn app.main:app --port 8088` 冒烟（health、上传预览、历史）

- [ ] **Step 3: 构建镜像并运行**（只读验证，不打印）

```bash
podman build -t lan-print-server .
podman run -d --name lan-print-server -p 8088:8088 \
  -v /home/ruanfumin/docker/print_server:/data \
  lan-print-server
curl -s localhost:8088/api/health && curl -s localhost:8088/api/printer/status
```
Expected: health ok；status 返回真实打印机在线信息（真机不可达则记录现状）

- [ ] **Step 4: 写 README.md**（中文）：功能清单、架构图、部署命令（含目录映射与环境变量表）、API 一览、**人工验证清单**（部署后需人工确认的项：真实出纸、PDF/PS 分支、双面方向、A3、页码范围实纸）、开发与测试命令、已知限制（无认证、暂存文件不自动清理）
- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "新增 Dockerfile 与 README：容器化部署说明及人工验证清单"
```

（若 git 尚未初始化用户身份/仓库，先 `git config` 用户信息并确认 `.git` 已存在——仓库已含 `.git`。）
