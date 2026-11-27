# 局域网打印服务（KONICA MINOLTA bizhub C368）

局域网内的一键网页打印服务：浏览器上传 PDF / Office 文档，服务端转成 PDF、按页码范围抽页，通过 IPP（RFC 8011 Print-Job）提交到 bizhub C368；IPP 失败自动降级 LPR（RFC 1179）。纯 Python 标准库 + FastAPI，容器一键部署。

## 功能清单

- 拖拽/选择上传：PDF、PNG/JPG/GIF、DOC/DOCX、XLS/XLSX（默认上限 100 MB）
- 服务端转换：PDF 直通；doc/xls 等经 LibreOffice 转 PDF（带 CJK 字体）
- 本地 pdf.js 预览：按页面范围过滤渲染，打印前可核对
- 打印设置：份数（默认 1）、单双面（单面 / 双面-长边 / 双面-短边）、纸张（A4 / A3）、页面范围（空 = 全部）、缩放（scale_percent，10–400%，默认 100，服务端 pypdf 缩放后提交）
- 页面尺寸归一：提交前自动把 PDF 页面归一到所选纸张的精确尺寸（页面尺寸与纸张不匹配时 bizhub C368 会把作业置为 stopped），内容等比适配并居中
- IPP Print-Job 提交：Job Template 属性（份数/双面/纸张）按 RFC 8011 编入 0x02 属性组
- LPR 兜底：IPP 被拒/不可达时自动改走 LPR，结果记入历史
- 打印机状态：只读 Get-Printer-Attributes，在线/离线、状态与支持介质
- 打印历史：SQLite 持久化（文件名、来源 IP、打印机、份数、单双面、纸张、页码范围、时间、状态）

## 架构

```text
浏览器单页（static/：index.html + app.js + style.css，pdf.js 本地加载）
   │
   ├─ POST /api/uploads ────────► 转换服务（PDF 直通 / LibreOffice）+ 页数解析
   ├─ GET  /api/uploads/{id}/pdf ► pdf.js 预览（按页码范围过滤）
   ├─ POST /api/prints ─────────► 页码抽页 ─► IppClient（IPP Print-Job，RFC 8011）
   │                                    └─失败─► LPR 兜底（RFC 1179）
   ├─ GET  /api/printer/status ─► Get-Printer-Attributes（只读）
   └─ GET  /api/history ────────► SQLite（/data/print_server.db）
```

## 部署（podman）

```bash
# 1. 构建镜像（含 LibreOffice、CJK 字体、pdf.js）
podman build -t lan-print-server .

# 2. 运行：宿主机目录映射到 /data（SQLite + 上传暂存）
mkdir -p /home/ruanfumin/docker/print_server
podman run -d --name lan-print-server -p 8088:8088 \
  -v /home/ruanfumin/docker/print_server:/data \
  lan-print-server

# 3. 只读验证
curl -s localhost:8088/api/health
curl -s localhost:8088/api/printer/status
```

浏览器访问 `http://<服务器IP>:8088/`。

### 环境变量（容器内用 `-e` 追加，字段名即环境变量名，env 前缀为空）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PRINTER_URI` | `ipp://192.168.10.86:631` | IPP 打印机地址（无路径，客户端自动补 `/`；注意：是 `PRINTER_URI`，不是 IPP_PRINTER） |
| `PRINTER_NAME` | `KONICA MINOLTA bizhub C368` | 显示用打印机名（历史表与状态回退值） |
| `LPR_HOST` | `192.168.10.86` | LPR 兜底主机 |
| `LPR_PORT` | `515` | LPR 兜底端口 |
| `LPR_QUEUE` | `lp` | LPR 队列名，须与打印机实际队列一致 |
| `DATA_DIR` | `/data` | 数据目录（SQLite + 上传暂存），即卷映射目标 |
| `CONVERT_TIMEOUT` | `120` | LibreOffice 转换单文件超时（秒） |
| `MAX_UPLOAD_MB` | `100` | 单文件上传大小上限（MB） |
| `PRINT_FORMAT` | `pdf` | 预留（当前提交前已统一转 PDF） |
| `HOST` / `PORT` | `0.0.0.0` / `8088` | 镜像 CMD 固定监听 `0.0.0.0:8088`，此两项暂未接入 CMD |

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 单页界面 |
| GET | `/api/health` | 健康检查 |
| POST | `/api/uploads` | 上传文件，转 PDF，返回 upload_id / 页数 / 预览地址 |
| GET | `/api/uploads/{upload_id}/pdf` | 预览用 PDF |
| POST | `/api/prints` | 提交打印（份数/双面/纸张/页码范围/缩放 scale_percent 10–400%），写入历史 |
| GET | `/api/printer/status` | 打印机状态（离线时 HTTP 200 + `online:false`） |
| GET | `/api/history?limit=50` | 打印历史，按提交倒序 |

交互式文档见 `/docs`（FastAPI Swagger）。

## 人工验证清单（真实出纸，需在办公网环境执行）

- [ ] PDF 单页 1 份：真实出纸，份数正确
- [ ] DOC/XLS 经 LibreOffice 转换后实纸（PDF 与转换两条分支都走通）
- [ ] 容器内执行 `uv run pytest tests/test_converter.py`（不 skip）并完成一次真实 DOCX→PDF 转换
- [ ] 双面-长边 / 双面-短边 翻页方向正确
- [ ] A3 纸张实纸（若打印机已装 A3）
- [ ] 页面范围（如 `1-3,5`）只出选中页、顺序正确
- [ ] 打印机离线时：打印页顶部状态区显示离线原因；提交返回 failed 并入历史
- [ ] 局域网内另一台设备打开 `http://<服务器IP>:8088/` 完成一次上传+打印

## 开发与测试

```bash
export PATH="$HOME/.local/bin:$PATH"   # uv 不在默认 PATH，每条命令都要带
uv sync                                 # 安装依赖
bash scripts/fetch_pdfjs.sh             # 下载 pdf.js 到 static/vendor/pdfjs/（预览用）
uv run pytest -v                        # 全量测试

# 本地运行：默认 DATA_DIR=/data 只在容器内可写，本地必须改
DATA_DIR=/tmp/lan-print uv run uvicorn app.main:app --port 8088
```

测试 skip 仅出现在两类场景：本机无 `soffice`（转换分支）、打印机不可达（状态只读用例）。

## 已知限制

- **无任何认证/鉴权**：仅建议在可信局域网使用
- **暂存文件不自动清理**：`/data/uploads/` 下成功转换后的原件与转换结果会累积，需定期手动清理（转换失败的半成品已写入即当场清理）
- **LPR 兜底不携带打印参数**：降级 LPR 时副本数/双面/纸张按打印机默认出（IPP 才带 Job Template 属性）
- **LPR 队列名须匹配**：默认 `lp`，与打印机不符时兜底会失败（`LPR_QUEUE` 覆盖）
- **真机全面实测未完成**：出纸质量、双面方向、A3 等项目见上方人工验证清单
