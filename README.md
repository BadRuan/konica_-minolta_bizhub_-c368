# 鸠江区水务局-局域网打印服务（KONICA MINOLTA bizhub C368）

局域网内的一键网页打印服务：浏览器上传 PDF / Office 文档，服务端转成 PDF、按页码范围抽页，通过 IPP（RFC 8011 Print-Job）提交到 bizhub C368；IPP 失败自动降级 LPR（RFC 1179）。前后端分离：Vue SPA 前端容器（nginx 终止 HTTPS，同时反代 API）+ FastAPI API 后端容器，`podman-compose` 一键部署。对外主入口 `https://<服务器IP>:8443`（本地 CA 自签证书，原 8088 自动 307 跳转）。

## 功能清单

- 拖拽/选择上传：PDF、PNG/JPG/GIF、DOC/DOCX、XLS/XLSX（默认上限 100 MB）
- 服务端转换：PDF 直通；doc/xls 等经 LibreOffice 转 PDF（内置 Fandol 0.4 兜底 + fontconfig 别名；本地提供授权原版公文字体时优先使用原版，Word 公文字体不再回退 DejaVu）
- 前端 pdf.js 预览：按页面范围过滤渲染，打印前可核对
- 打印设置：份数（默认 1）、单双面（默认双面-长边 / 可选单面 / 双面-短边）、纸张（A4 / A3）、页面范围（空 = 全部）、缩放（scale_percent，10–400%，默认 100，服务端 pypdf 缩放后提交）
- 页面尺寸归一：提交前自动把 PDF 页面归一到所选纸张的精确尺寸（页面尺寸与纸张不匹配时 bizhub C368 会把作业置为 stopped），内容等比适配并居中
- IPP Print-Job 提交：Job Template 属性（份数/双面/纸张）按 RFC 8011 编入 0x02 属性组
- LPR 兜底：IPP 被拒/不可达时自动改走 LPR，结果记入历史
- 打印机状态：只读 Get-Printer-Attributes，在线/离线、状态与支持介质；新增 `printer_ip/printer_mac/discovery` 字段（发现来源 `snmp`/`ipp-dns-sd`/静态回退）
- 按 MAC 定位与自动发现：锁定 bizhub C368 的 MAC，断电重启 IP 漂移后自动扫描局域网（SNMP 精确匹配优先，IPP 名称后缀兜底），新 IP 自动用于 IPP/LPR；结果缓存到 `DATA_DIR/printer_location.json`
- 打印历史：SQLite 持久化（文件名、来源 IP、打印机、份数、单双面、纸张、页码范围、时间、状态），以上传文件为单位——上传成功即记「未打印」，同一文件再次打印刷新同一条记录，不会漏记
- 历史查询：按文件名关键字、状态（未打印/已提交/失败）、日期范围筛选，支持分页并返回总条数
- 运行统计：`GET /api/stats` 返回累计打印次数与用纸张数（仅统计已提交）及累计服务设备数（不同来源 IP 数，含未打印记录），`since: 2026-11-26`；存量记录自动回填
- 打印测试页：内置生成 A4 测试页（网格+灰阶），「单页」=单面 1 张、「双页」=双面 2 页，一键提交并入历史
- 暂存文件自动清理：上传暂存超过 30 天自动删除（启动时执行一次，之后每 24 小时一次）
- 更新日志：站内「更新日志」页按版本记录功能变化（数据在前端 `print_server_vue/src/data/changelog.ts` 维护）
- HTTPS 访问（v1.16）：nginx 在 8443 终止 TLS（TLS 1.2/1.3 + HTTP/2），浏览器经 8443 入口的上传/历史/API 流量加密；本地自建 CA（脚本 `scripts/gen-lan-cert.sh`）签发服务器证书并含服务器 IP/主机名 SAN，客户端一次性安装根 CA 即无警告；原 8088 只保留 `/healthz`、`/ca.crt` 与 307 跳转

## 架构

```text
浏览器（LAN）── :8443 (HTTPS) ──► nginx（frontend 容器，TLS 终止 + Vue SPA + 反向代理；pasta 网络，保留客户端来源 IP）
  │                                 ├─ SPA（try_files）──────────► print_server_vue 构建产物
  │                                 ├─ /api/* ──────────────────► host.containers.internal:8089（宿主机回连 backend:8088）
  │                                 └─ /docs /redoc /openapi.json ► host.containers.internal:8089
  └─ :8088 (HTTP) ──► 仅 /healthz、/ca.crt（下载根证书）与其余路径 307 跳转 https://<host>:8443

backend 内部处理：
   POST /api/uploads ────────► 转换服务（PDF 直通 / LibreOffice）+ 页数解析
   GET  /api/uploads/{id}/pdf ► PDF 预览（前端 pdf.js 渲染）
   POST /api/prints ─────────► 页码抽页 ─► IppClient（IPP Print-Job，RFC 8011）
                                        └─失败─► LPR 兜底（RFC 1179）
   GET  /api/printer/status ─► Get-Printer-Attributes（只读）
   GET  /api/history ────────► SQLite（/data/print_server.db）
```

本仓库只包含 API 后端与部署接入样例（`docker-compose.yml.example`、`docs/`）；前端（Vue 3 + Vite）在 `print_server_vue` 仓库。真实部署入口是**工作区根目录**的聚合 `docker-compose.yml`（真实文件，非软链接；根目录不在 Git 中，换机后按样例重建）。架构与 API 契约见设计文档 [docs/superpowers/specs/2026-11-29-前后端分离设计.md](docs/superpowers/specs/2026-11-29-前后端分离设计.md)。

## 部署（podman-compose）

前后端双容器由**工作区根目录**的聚合 `docker-compose.yml` 编排（`backend` = 本仓库镜像，`frontend` = `print_server_vue` 镜像，nginx 对外 8443 HTTPS 并反代 API；8088 仅健康检查/根证书下载/307 跳转）。该文件是真实文件（不再是软链接），且根目录不在任何 Git 仓库中；本仓库的 `docker-compose.yml.example` 是前后端聚合编排接入样例（含 backend/frontend 服务），用于核对漂移。

```bash
# 1. 起两个容器（backend 构建含 LibreOffice、CJK 字体；frontend 为 nginx SPA + 反代 + TLS 终止）
cd <工作区根>   # 即 KONICA_MINOLTA_bizhub_C368 与 print_server_vue 所在目录
cp .env.example .env                          # 按需填写 PRINTER_MAC 等（.env 不入库/不入镜像）
bash KONICA_MINOLTA_bizhub_C368/scripts/gen-lan-cert.sh  # 生成 HTTPS 证书到 ./certs（缺证书 nginx 启不来）
mkdir -p /home/ruanfumin/docker/print_server  # 卷：SQLite + 上传暂存
BUILDAH_FORMAT=docker podman-compose build    # podman 默认 OCI 会丢弃 HEALTHCHECK，用 docker 格式构建
podman-compose up -d

# 2. 只读验证
curl -s http://127.0.0.1:8088/healthz                        # frontend 健康检查
curl -sI http://127.0.0.1:8088/ | grep -iE '^HTTP|^location' # 307 → https://...:8443/
curl --cacert certs/ca.crt -s https://127.0.0.1:8443/api/health
curl --cacert certs/ca.crt -s https://127.0.0.1:8443/api/printer/status  # 含 printer_ip/printer_mac/discovery
```

浏览器访问 `https://<服务器IP>:8443/`（HTTPS 主入口，由 nginx 提供 SPA 并把 `/api/*`、`/docs` 等反代到 backend）。首次访问前把 `certs/ca.crt` 安装到客户端受信任根证书（可经 `http://<服务器IP>:8088/ca.crt` 下载），否则浏览器会提示证书警告；各系统信任步骤、换 IP/续期与安全说明见 [部署说明](docs/superpowers/部署说明.md)。

> **首次从旧 pod 迁移**：编排改为 `x-podman.in_pod: false` 且 backend 用 `userns_mode: keep-id`（keep-id 与 pod 共享 user namespace 不能共存）。若现有 `pod_print_server` pod 仍在运行，需先 `podman-compose down` 确认 pod 消失，再 `podman-compose up -d --force-recreate`。数据卷目录不受影响，步骤与回滚见 [部署说明](docs/superpowers/部署说明.md)。

### 中文字体（Fandol 0.4）与容器加固

- **字体资产**：`assets/fonts/` 内置 Fandol 0.4 的 6 个 OTF（FandolFang/Song/Song-Bold/Kai/Hei/Hei-Bold）+ `COPYING` + `README` + `SHA256SUMS`；构建期 `COPY` 到镜像 `/usr/share/fonts/opentype/fandol` 并 `fc-cache -f`，不依赖 CTAN 在线可用性。许可为 **GPL v3 + GPL Font Exception**，可随镜像分发，`COPYING` 必须保留。
- **原版字体优先（v1.10）**：单位授权的原版公文字体放在 `assets/fonts-licensed/`（`仿宋_GB2312`、`方正小标宋`、`simsun/simhei/simkai`、`msyh` 等）。字体二进制被 `.gitignore` 排除，**不进 Git**；但 `.dockerignore` 不排除该目录，本地构建时 `COPY` 到 `/usr/share/fonts/truetype/licensed`，fontconfig 优先匹配原版 family，缺失时才回落到 Fandol/Noto。公开仓库克隆只有 README/.gitkeep，构建仍成功（Fandol 兜底）。
- **等价映射**：`assets/fontconfig/99-zh-cn-office-fonts.conf` 安装到 `/etc/fonts/conf.d/`，覆盖 29 个公文族名——仿宋系 → `FandolFang`，宋/小标宋系 → `FandolSong`，楷体系 → `FandolKai`，黑体系 → `FandolHei`，微软雅黑/等线系 → `Noto Sans CJK SC`；原版字体存在时各系第一条 prefer 改为原版 family。完整别名表见 [设计规格 4 节](docs/superpowers/specs/2026-12-10-打印字体补充-design.md)。
- **保真度与分发**：Fandol 是**开源等价替代，不是方正/微软原版**；字形有细微差异。拿到授权原版后，PDF 会内嵌原版字体（实测 sample1/sample2 的仿宋/小标宋/宋体/黑体/楷体均为原版）。含商业字体的镜像**只能内网使用，禁止推送到公网 registry**；换机器部署时把字体文件放回 `assets/fonts-licensed/` 再 `BUILDAH_FORMAT=docker podman-compose build backend`。
- **加固**：backend `FROM python:3.13-slim@sha256:...`（digest 钉死）、uid/gid 1000 的 `app` 用户 + `USER app`、`HEALTHCHECK` 每 30s 请求 `http://127.0.0.1:8088/api/health`；frontend 为 `nginx-unprivileged`（`USER 101`，容器内监听 8080 跳转/元数据与 8443 TLS，compose 对外 `8088:8080` 与 `8443:8443`；证书目录只读挂载，`HEALTHCHECK` 走 `/healthz`）。运行期不需要 root，LibreOffice 的 `HOME=/home/app` 可写。

### 环境变量（容器内用 `-e` 追加，字段名即环境变量名，env 前缀为空）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PRINTER_URI` | `ipp://192.168.10.86:631` | IPP 打印机地址（无路径，客户端自动补 `/`；注意：是 `PRINTER_URI`，不是 IPP_PRINTER） |
| `PRINTER_NAME` | `KONICA MINOLTA bizhub C368` | 显示用打印机名（历史表与状态回退值） |
| `LPR_HOST` | `192.168.10.86` | LPR 兜底主机 |
| `LPR_PORT` | `515` | LPR 兜底端口 |
| `LPR_QUEUE` | `lp` | LPR 队列名，须与打印机实际队列一致 |
| `PRINTER_MAC` | `00:20:6b:b6:78:54` | 按 MAC 锁定目标打印机；断电重启 IP 漂移后自动发现（仅这一个 MAC，不猜测同型号其他机器） |
| `PRINTER_SCAN_ENABLED` | `true` | 启用启动扫描与周期巡检；`false` 时只用静态 `PRINTER_URI`/`LPR_HOST` |
| `PRINTER_SCAN_SUBNET` | `auto` | `auto`=按缓存 IP→静态 IP 推导 /24；也可显式 `192.168.10.0/24`（地址数上限 1024） |
| `PRINTER_SCAN_PORT` | `631` | 扫描探测端口（IPP） |
| `PRINTER_SCAN_TIMEOUT` | `0.35` | 单地址 TCP 连接超时（秒） |
| `PRINTER_SCAN_CONCURRENCY` | `128` | 扫描并发上限 |
| `PRINTER_SCAN_INTERVAL` | `300` | 周期巡检间隔（秒，下限 60） |
| `PRINTER_SNMP_COMMUNITY` | `public` | SNMPv2c community（只读 ifPhysAddress；打印机关闭 SNMP 时退化为 IPP 名称后缀匹配） |
| `PRINTER_SNMP_TIMEOUT` | `0.5` | SNMP 请求超时（秒） |
| `DATA_DIR` | `/data` | 数据目录（SQLite + 上传暂存），即卷映射目标 |
| `CONVERT_TIMEOUT` | `120` | LibreOffice 转换单文件超时（秒） |
| `MAX_UPLOAD_MB` | `100` | 单文件上传大小上限（MB） |
| `PRINT_FORMAT` | `pdf` | 预留（当前提交前已统一转 PDF） |
| `HOST` / `PORT` | `0.0.0.0` / `8088` | 镜像 CMD 固定监听 `0.0.0.0:8088`，此两项暂未接入 CMD |

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| POST | `/api/uploads` | 上传文件，转 PDF，返回 upload_id / 页数 / 预览地址 |
| GET | `/api/uploads/{upload_id}/pdf` | 预览用 PDF |
| POST | `/api/prints` | 提交打印（不传 `sides` 默认 `two-sided-long-edge`；份数/双面/纸张/页码范围/缩放 scale_percent 10–400%/逐页旋转 page_rotations：原文件页码→0/90/180/270°），刷新对应历史记录 |
| POST | `/api/prints/test` | 提交打印测试页（`sides`：单页/双页），历史记「打印测试页」 |
| GET | `/api/printer/status` | 打印机状态（离线时 HTTP 200 + `online:false`） |
| GET | `/api/history` | 打印历史，按提交倒序；参数 `limit`/`offset` 分页、`status`/`keyword`/`date_from`/`date_to` 筛选，返回 `{items, total}` |
| GET | `/api/stats` | 运行统计，返回 `{print_count, sheet_count, device_count, since}`（打印/用纸仅统计已提交；device_count 为不同来源 IP 数，全部状态计入） |

交互式文档见 `/docs`（FastAPI Swagger，经 nginx 反代）。

## 开发与测试

```bash
export PATH="$HOME/.local/bin:$PATH"   # uv 不在默认 PATH，每条命令都要带
uv sync                                 # 安装依赖
uv run pytest -v                        # 全量测试

# 字体落字测试（需 podman；先构建专用镜像）
podman build -t localhost/print_server_backend:fonttest .
FONT_PDF_E2E=1 FONT_TEST_IMAGE=localhost/print_server_backend:fonttest \
  uv run pytest -q tests/test_licensed_fonts.py tests/test_font_pdf_semantics.py

# 本地运行：默认 DATA_DIR=/data 只在容器内可写，本地必须改
DATA_DIR=/tmp/lan-print uv run uvicorn app.main:app --port 8088
```

测试 skip 仅出现在三类场景：本机无 `soffice`（转换分支）、打印机不可达（状态只读用例）、未设 `FONT_PDF_E2E=1`/`FONT_TEST_IMAGE`（17 字族真实落字用例）。CI 若要覆盖字体，必须显式构建镜像并打开这两个门控，否则这部分是 skip 而不是通过。

**并发启动的 SQLite 写锁有限重试（既有偏差说明）**：`app/repository/jobs.py` 的 `init_db` 捕获 `database is locked` 时最多重试 4 次（0.05s 起线性退避），非 locked 的 `OperationalError` 立即抛出、不吞异常。保留理由：并发启动的测试与容器重启场景可见锁竞争，根因是 `BEGIN IMMEDIATE` 事务升级死锁检测不走 `busy_timeout`；迁移整体回滚可安全重入，且重试次数有上限。该偏差以独立审查结论为准（t5/t14），未改动任何测试断言。

**前端状态页 e2e（本机/CI 验收口径）**：测试在 `../print_server_vue`，必须带 `CI=true` 跑（Playwright 会隐藏浏览器窗口，避免无 X server 时报错；有 Xvfb 时也可 `xvfb-run -a npx playwright test`）：

```bash
cd ../print_server_vue && CI=true npx playwright test e2e/printer-status.spec.ts --project=chromium
```

## 已知限制

- **无任何认证/鉴权**：仅建议在可信局域网使用
- **发现能力依赖打印机开放端口**：优先 SNMPv2c（UDP 161）读 `ifPhysAddress` 精确匹配 MAC；打印机禁用 SNMP 时退化为 IPP `printer-dns-sd-name` 的 MAC 后缀匹配（需能连 631）。若扫描到多台后缀相同的设备，按“歧义”拒绝更新并保留上次已知位置，不会随便挑一台。
- **扫描流量**：启动阶段按 10/30/60 秒退避扫描，之后按 `PRINTER_SCAN_INTERVAL`（默认 5 分钟）巡检，只扫描配置网段与 631 端口、地址上限 1024；纯内网只读，不打印、不改打印机设置。
- **根目录聚合编排不在 Git 中**：工作区根不是 Git 仓库，`docker-compose.yml`、`.env`、`.env.example` 需换机后按本仓库 `docker-compose.yml.example` 重建；HTTPS 证书（`certs/`、`certs-ca/`）也不入库，换机后重新运行 `scripts/gen-lan-cert.sh`（客户端需重新信任新 CA）；漂移检查见 [部署说明](docs/superpowers/部署说明.md)。
- **8089 为 frontend 回连的内部明文端口**：为配合 pasta 网络，backend 发布在宿主机 `0.0.0.0:8089`（并非网络隔离，后端无鉴权）；局域网客户端可直接访问 `http://<服务器IP>:8089`，HTTPS 只保护经 nginx 8443 的入口流量。需在宿主机防火墙限制 8089 仅允许宿主/frontend 回连，或接受可信局域网内的该暴露面。
- **HTTPS 为本地 CA 自签证书**：浏览器无警告的前提是每台客户端安装并信任根 CA；证书 SAN 必须覆盖实际访问的 IP/域名；服务器私钥 `certs/server.key` 需 644 供容器 uid 101 读取（rootless 限制），CA 私钥只在宿主机 `certs-ca/`（600）且不得挂载进容器；不启用 HSTS。
- **暂存文件保留 30 天**：`/data/uploads/` 下原件与转换结果保留 30 天后由服务自动清理（转换失败的半成品当场清理）
- **LPR 兜底不携带打印参数**：降级 LPR 时副本数/双面/纸张按打印机默认出（IPP 才带 Job Template 属性）
- **LPR 队列名须匹配**：默认 `lp`，与打印机不符时兜底会失败（`LPR_QUEUE` 覆盖）
- **部分打印场景未逐项实测**：已真机验证 PDF 与 DOCX 转换出纸；双面翻页方向、A3 实纸、页面范围组合等未逐项核对
