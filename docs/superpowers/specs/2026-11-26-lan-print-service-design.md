# 局域网 Web 打印服务 · 设计文档

日期：2026-11-26
状态：待评审

## 1. 背景与意图

在局域网内部署一个 Web 打印服务，让办公室用户通过浏览器上传常见文件、预览后打印到指定打印机，并能查看打印机状态与历史打印任务。

已知环境：

- 打印机：KONICA MINOLTA bizhub C368，局域网 IP `192.168.10.86`
- 实测连通性（2026-11-26）：515（LPR）、631（IPP）、9100（raw）三个端口全部可达
- 宿主机：Debian 13 (trixie)，podman 5.4.2，Python 3.13.5，uv 已安装
- 交付仓库：`/home/ruanfumin/dev_project/KONICA_MINOLTA_bizhub_C368`

## 1.1 已确认的关键决策（builder check 后与需求方确认）

1. **预览一致性口径**：前端按页码范围过滤预览——设置页码范围后预览只显示选中页；纸张尺寸（A4/A3）差异不在预览中模拟，仅下发给打印机。
2. **打印机认证**：bizhub C368 未启用用户代码/用户认证，打印请求不携带任何凭据，历史表不加认证字段。
3. **真实打印验证**：实现阶段**不向打印机发送真实打印任务**；IPP/打印机相关分支（PDF-vs-PS、sides 支持）以协议响应为验收参考，出纸验证由需求方部署后按人工验证清单执行（README 附清单）。

## 2. 目标 / 非目标

### 目标

1. 上传并打印常见文件：图片（png/jpeg/gif）、文档（doc/docx/xls/xlsx/pdf）。
2. 打印前浏览器内预览（所见即所得：预览的 PDF 就是实际送往打印机的内容）。
3. 打印设置：单面/双面（双面可选长边/短边翻页）、份数、纸张尺寸（默认 A4，支持 A3）、页面范围。
4. 通过打印机协议获取并展示打印机状态（在线/离线、状态原因、支持的纸张等）。
5. 记录最近打印任务：文件名、上传方 IP、打印机、份数、单双面、具体打印时间。
6. 历史记录持久化，Docker/podman 目录映射到宿主机 `/home/ruanfumin/docker/print_server`。
7. 交付 Dockerfile（podman 部署）、README、git 中文提交。

### 非目标

- 不做多用户认证/权限系统（局域网内部使用，历史记录对所有人可见）。
- 不做扫描、复印等打印机其他能力。
- 不做打印任务的取消/重排管理界面（打印机状态页展示队列概况即可）。
- 不支持 ppt/pptx、ofd 等未列出的格式（架构上留扩展点即可）。

### 反目标（明确要避免的）

- 不引入 CUPS daemon 作为服务端依赖（用轻量直接协议实现，避免守护进程配置复杂度）。
- 不引入需要前端构建链的重型框架（前端为无构建静态页）。

## 3. 方案选型（已决策）

| 方案 | 描述 | 结论 |
| --- | --- | --- |
| A | 直接部署 hanxi/cups-web 成品镜像 | 否：历史记录字段（上传方 IP、单双面）不确定是否满足，附带大量用不上的功能，交付物只是一层薄封装 |
| B | fork cups-web 裁剪改造 | 否：Go + Vue 大型代码库，阅读与裁剪成本超过自建 |
| C | 自建轻量服务，借鉴 cups-web 的架构实践 | **采用**：字段级贴合需求、代码量可控、交付物完整 |

选型说明：方案 C 复用了 cups-web 验证过的技术路线（文档转 PDF → 预览 → 协议提交、SQLite 持久化），不是闭门造车；差异在于打印协议层不用 CUPS daemon，而用直接 IPP 实现（打印机 631 端口已实测可达，且可现场验证）。

## 4. 技术栈

- **后端**：Python 3.13 + FastAPI + uvicorn，uv 管理依赖（`pyproject.toml` + `uv.lock`）。
- **打印协议**：
  - 主通道 **IPP**（RFC 8010/8011，直连 `ipp://192.168.10.86:631`）：
    - `Get-Printer-Attributes` 获取状态与能力（printer-state、printer-state-reasons、media-supported 等）；
    - `Print-Job` 提交任务，作业模板属性携带 `copies`、`sides`（one-sided / two-sided-long-edge / two-sided-short-edge）、`media`（iso_a4_210x297mm / iso_a3_297x420mm）。
    - IPP 编解码为项目内最小实现（纯 socket，约 2 个源文件），不依赖第三方 daemon。
  - 兜底通道 **LPR**（RFC 1179，`192.168.10.86:515`）：IPP 提交失败时降级，选项通过 LPR 控制文件与 PDF 内容体现（页面范围/纸张在服务端预处理，双面属性尽力而为）。
- **文档转换**：LibreOffice headless（`soffice --headless --convert-to pdf`）把 doc/docx/xls/xlsx 转为 PDF；图片用 Pillow 合成为 PDF。转换统一产出 PDF，**预览与打印使用同一份 PDF**（保证所见即所得）。
- **页面范围**：服务端用 pypdf 从 PDF 中抽取指定页（不依赖打印机是否支持 page-ranges 属性，行为确定）。
- **持久化**：SQLite（Python 内置 `sqlite3`，WAL 模式），文件位于数据目录 `/data/print_server.db`。
- **前端**：无构建静态页（原生 HTML/CSS/JS + Fetch API），PDF 预览用 vendored 的 pdf.js（Docker 构建时下载到镜像内，浏览器只从本服务加载，不依赖外网）。
- **部署**：Dockerfile（python:3.13-slim + libreoffice + 字体），podman 运行，端口 `8088`，目录映射 `-v /home/ruanfumin/docker/print_server:/data`。

## 5. 模块划分

```
浏览器 (static/)
  ├── 上传 + 预览页      index.html / app.js
  ├── 打印设置（份数/单双面/纸张/页码范围）
  ├── 打印机状态页
  └── 历史记录页
        │ HTTP/JSON (:8088)
FastAPI (app/)
  ├── api/               路由层：上传、打印、状态、历史
  ├── services/          业务层
  │   ├── converter      LibreOffice / Pillow → PDF
  │   ├── pdf_utils      pypdf 页面范围抽取
  │   ├── ipp_client     IPP 编解码 + 状态查询 + Print-Job
  │   └── lpr_client     LPR 兜底提交
  ├── repository/        数据层：jobs 表读写（sqlite3）
  └── models             pydantic 请求/响应模型
        │
SQLite (/data/print_server.db) ←→ podman -v /home/ruanfumin/docker/print_server:/data
```

分层规则：路由层不写业务逻辑；数据校验与序列化统一走 pydantic；配置（打印机地址、端口、数据目录、端口 8088）全部走环境变量 / pydantic-settings，不硬编码。

## 6. 目录结构

```
KONICA_MINOLTA_bizhub_C368/
├── Dockerfile
├── README.md
├── pyproject.toml
├── uv.lock
├── .dockerignore
├── .gitignore
├── app/
│   ├── main.py              # FastAPI 入口、静态文件托管、启动初始化
│   ├── config.py            # pydantic-settings 配置
│   ├── models.py            # pydantic 模型（上传响应、打印请求、状态、历史）
│   ├── api/
│   │   ├── uploads.py       # POST /api/uploads（上传→转换→返回预览 id）
│   │   ├── prints.py        # POST /api/prints（提交打印）
│   │   ├── printer.py       # GET  /api/printer/status、/api/printer/queue
│   │   └── history.py       # GET  /api/history
│   ├── services/
│   │   ├── converter.py
│   │   ├── pdf_utils.py
│   │   ├── ipp_client.py
│   │   └── lpr_client.py
│   └── repository/
│       └── jobs.py          # 历史任务读写
├── static/
│   ├── index.html           # 单页应用（上传/预览/设置/状态/历史 四个视图）
│   ├── app.js
│   ├── style.css
│   └── vendor/pdfjs/        # 构建镜像时下载的 pdf.js（不入库，.gitignore）
├── tests/
│   ├── test_pdf_utils.py
│   ├── test_ipp_codec.py
│   └── test_history_api.py
└── docs/superpowers/specs/  # 本设计文档
```

## 7. 数据模型

`jobs` 表（历史打印任务）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| id | INTEGER PK | 自增 |
| filename | TEXT | 原始文件名 |
| client_ip | TEXT | 上传方 IP（从请求的 X-Forwarded-For / 直连地址取） |
| printer | TEXT | 打印机标识（如 `KONICA MINOLTA bizhub C368@192.168.10.86`） |
| copies | INTEGER | 份数 |
| duplex | TEXT | `单面` / `双面-长边` / `双面-短边` |
| paper_size | TEXT | `A4` / `A3` |
| page_range | TEXT | 页面范围原文（如 `1-3,5`，全页为空） |
| submitted_at | TEXT | 打印时间（ISO 8601，本地时区） |
| status | TEXT | `submitted` / `failed`（IPP 返回结果） |
| ipp_job_id | TEXT | 打印机返回的作业 id（如有） |
| error | TEXT | 失败原因（如有） |

上传暂存文件放 `/data/uploads/`，打印完成后保留（供预览重看），不做自动清理（非目标；README 中注明可手动清理）。

## 8. 接口设计

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/uploads` | multipart 上传 → 校验扩展名 → 转 PDF → 返回 `{upload_id, filename, page_count, preview_url}` |
| GET | `/api/uploads/{id}/pdf` | 返回预览 PDF（pdf.js 加载） |
| POST | `/api/prints` | `{upload_id, copies, sides, paper_size, page_range}` → 抽页 → IPP 提交 → 写历史 → 返回结果 |
| GET | `/api/printer/status` | IPP Get-Printer-Attributes → 在线状态、状态原因、支持纸张 |
| GET | `/api/history?limit=50` | 最近打印任务列表（按时间倒序） |

错误处理：定义业务异常并在统一异常处理器转换为标准错误响应 `{detail: ...}`；禁止裸 except；日志用 logging 结构化字段（client_ip、filename、job_id）。

## 9. 打印流程

```
上传 → 扩展名白名单校验 → 转 PDF（doc/xls 走 LibreOffice，图片走 Pillow，pdf 直通）
     → 返回预览（浏览器 pdf.js 渲染同一份 PDF）
用户设置 → POST /api/prints
     → pypdf 按 page_range 抽页（有范围时）
     → IPP Print-Job（携带 copies/sides/media）→ 失败则降级 LPR
     → 写 jobs 表 → 前端展示结果
```

风险与对策（已确认：实现阶段不发送真实打印任务，仅做只读 IPP 探测）：

- **IPP Print-Job 是否被 C368 接受 PDF 内容类型**：实现阶段只发只读的 `Get-Printer-Attributes` 探测（不产生出纸），确认打印机 IPP 能力；真实打印走 README 附带的人工验证清单。若部署后发现打印机拒收 PDF，LibreOffice 改产出 PostScript（`--convert-to ps`）作为打印通道内容，预览仍用 PDF（转换为双产物）——代码中 converter 输出格式做成可配置，此分支只需改配置不改代码。
- **`sides` 属性是否被 C368 接受**：实现阶段读取 `Get-Printer-Attributes` 返回的 `sides-supported` 属性判断打印机是否声明支持双面；是否真正生效留待人工验证清单确认，README 说明限制。
- **容器内 LibreOffice 体积**：镜像约 1GB 级，属已接受的代价（相比引入 CUPS daemon 仍是更小的复杂度）。

## 10. 部署

```bash
podman build -t lan-print-server .
podman run -d --name lan-print-server \
  -p 8088:8088 \
  -v /home/ruanfumin/docker/print_server:/data \
  -e PRINTER_URI=ipp://192.168.10.86:631/printers/... \
  -e PRINTER_NAME="KONICA MINOLTA bizhub C368" \
  lan-print-server
```

- 宿主机映射目录 `/home/ruanfumin/docker/print_server` 保存 SQLite 与上传文件。
- 打印机地址、名称、监听端口均可用环境变量覆盖，默认值面向本需求（192.168.10.86、8088）。

## 11. 测试与验收

- 单元测试（pytest）：IPP 编解码（组包/解包往返）、页面范围解析、历史记录 API、转换管线（用样例文件）。
- 只读协议验证：对真实打印机执行 `Get-Printer-Attributes`，确认状态接口返回真实数据（不产生出纸）。
- 手工验收对照 6 条需求逐条核验；**真实出纸测试不在实现阶段进行**，README 附「人工验证清单」（含 PDF/PS、双面方向、A3 等待部署后确认的项）。
- `uv run pytest` 全绿后才算完成；验证命令的输出会附在交付说明中。

## 12. 留给实现者决定的细节

- IPP/LPR 客户端内部的类与函数切分。
- 前端四个视图的交互细节（单页内 tab 或滚动区）。
- 历史记录分页方式（limit/offset 即可）。
- 转换超时、文件大小上限的默认值（给出合理默认并在 README 说明）。
