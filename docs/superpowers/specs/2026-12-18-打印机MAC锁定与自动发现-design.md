# 打印机 MAC 锁定与断电重启自动发现 · 设计规格

- 日期：2026-12-18
- 状态：待用户批准（阶段 0 产出）
- 范围：`KONICA_MINOLTA_bizhub_C368`（后端 + 部署编排）、`print_server_vue`（前端状态卡）
- 关联需求：断电重启后局域网 IP 重分配，按 MAC 找到目标打印机并自动使用；前端打印机状态显示准确。

## 1. 背景与目标

局域网内打印机由 DHCP 分配地址，断电重启后 IP 会变化；当前后端把 IPP/LPR 目标写死为 `ipp://192.168.10.86:631` 与 `192.168.10.86`，IP 一变即打印失败，只能人工改配置。前端 `PrinterStatusCard.vue` 只在 `onMounted` 拉取一次状态，之后不刷新，页面上的“在线/状态”会长期停留在旧值，看起来不准确。

目标：

1. 以 **MAC 地址**作为打印机的唯一身份（用户确认目标：`00:20:6b:b6:78:54`，当前 IP `192.168.10.86`）。
2. 断电重启后（含后端容器重启）自动扫描局域网、按 MAC 找到打印机 IP，并让 IPP 打印、LPR 兜底、状态查询全部使用发现到的 IP。
3. 打印机中途换 IP 时能自愈：打印/状态失败触发一次重新发现并重试。
4. 前端状态准确：自动刷新、显示真实后端状态、展示“发现到的 IP / MAC / 最近一次扫描结果 / 最后更新时间”，离线时区分离线原因而不是只显示一句错误。
5. 部署仍可一键复现：根目录聚合 `docker-compose.yml`、非 root、健康检查、`podman-compose up --build` 可启动。

非目标：

- 不做打印机 Web 管理、不做驱动安装、不接管 DHCP。
- 不支持跨网段/多播 DNS-SD 发现（`ipp`/SNMP 直连即可）。
- 不引入新的 Python/前端依赖（发现能力仅用标准库 + 现有 `httpx`/IPP 客户端）。
- 不改动打印业务语义（页码、双面、纸张、缩放、历史记录规则保持）。

## 2. 现状与实测证据

### 2.1 打印机身份（2026-12-18 实测）

| 项目 | 目标打印机 | 同网段另一台 C368 |
|---|---|---|
| IP | `192.168.10.86` | `192.168.10.210` |
| MAC（宿主 ARP / SNMP） | `00:20:6b:b6:78:54` | `00:20:6b:b6:3a:5b` |
| IPP `printer-make-and-model` | `KONICA MINOLTA bizhub C368` | 同左 |
| IPP `printer-dns-sd-name` | `KONICAMINOLTA-bizhub-C368-B6-78-54` | `...-B6-3A-5B` |
| IPP `printer-name` | 空（需回退 `PRINTER_NAME`） | 空 |
| SNMP v1/v2c `public` 读 `ifPhysAddress.1` | 返回 `00:20:6b:b6:78:54` | 返回 `00:20:6b:b6:3a:5b` |
| 端口 515/631/9100 | open | open |

另发现 `192.168.10.155` 也开放 515/631/9100，但 IPP 无型号、SNMP 无应答，身份不明，**不能仅凭“端口开放”或“型号相同”认定目标**，必须按 MAC 匹配。

### 2.2 容器网络可行性（已实测）

- 后端镜像 `localhost/print_server_backend:latest` 在默认 bridge 网络内：
  - TCP `192.168.10.86:631` 连接成功；
  - SNMP v2c UDP 161 读 `1.3.6.1.2.1.2.2.1.6.1` 成功，返回目标 MAC。
- 结论：**无需把 backend 改成 host 网络**，也无需新增 SNMP 依赖，用标准库即可。
- 宿主并发 TCP 扫描 `192.168.10.0/24:631`（128 并发、0.35s 超时）实测约 0.9s；`/proc/net/arp` 能直接看到目标 MAC（仅宿主可用，容器内不可见，故不作为容器方案）。

### 2.3 代码现状

- `app/config.py`：`printer_uri="ipp://192.168.10.86:631"`、`lpr_host="192.168.10.86"`，静态 IP。
- `app/api/printer.py:28` 每次请求直接 `IppClient(settings.printer_uri)`；异常只返回 `{online:false,error}`。
- `app/api/prints.py:169` 直接 `IppClient(settings.printer_uri)` 提交；`IppError` 后走 LPR（`settings.lpr_host`）。
- `app/main.py` lifespan 只做建表 + 清理任务，无后台发现任务。
- `print_server_vue/src/components/PrinterStatusCard.vue:55` 仅 `onMounted(load)`；无轮询、无“最后更新”、无 IP/MAC。
- `print_server_vue/src/api/types.ts:68` `PrinterStatus` 判别联合，离线分支只有 `error`。
- 前后端无共享 schema 生成，接口字段需手工同步（已纳入测试与审查项）。

## 3. 方案对比与选择

| 方案 | 做法 | 优点 | 缺点 | 结论 |
|---|---|---|---|---|
| A. host 网络 + 读宿主 ARP | backend 改 `network_mode: host`，扫描后读 `/proc/net/arp` | MAC 最直接最准 | backend 与 frontend 的 8088 端口冲突需改端口/健康检查/反代；部署面改动大；rootless podman 下与 keep-id 需复核 | 不选 |
| B. bridge + TCP 扫描 + SNMP 取 MAC，IPP dns-sd 兜底 | 并发扫 `/24:631`，对候选 IP 用极简 SNMP 读 `ifPhysAddress.1`；SNMP 不可用时用 IPP `printer-dns-sd-name` 末 6 位匹配 | 已实测容器内可用；无新依赖；不改网络模式；同时拿到全 MAC 与可读名称 | 若打印机 SNMP 关闭则退化为 3 字节匹配；扫描 254 台约 1s | **采用** |
| C. 仅 IPP dns-sd 名末 6 位 | 只扫 631 + IPP 查名字 | 最简单 | 不是完整 MAC，同名后缀有误匹配风险 | 仅作兜底 |

用户选择：**B**，目标的 MAC 为 `00:20:6b:b6:78:54`。

## 4. 详细设计

### 4.1 模块划分

```text
app/config.py                 新增发现相关配置（MAC、扫描网段/节奏/并发、SNMP）
app/services/network_scan.py  纯标准库 asyncio 端口扫描（无第三方依赖）
app/services/snmp_mac.py      极简 SNMPv2c GET（BER 编解码 + ifPhysAddress.1 → MAC）
app/services/discovery.py     身份匹配、缓存、并发去重、后台巡检、URI 解析
app/api/printer.py            状态查询改用 resolver，失败触发发现并重试
app/api/prints.py             IPP/LPR 目标改用 resolver，失败触发发现并重试一次
app/main.py                   lifespan 启动发现后台任务，退出取消
```

分层保持现状：api 只做协议与错误映射，discovery 属于 service，持久化只写 `data_dir` 下 JSON 缓存（历史库不动）。

### 4.2 配置项（新增，均可环境变量覆盖，默认值面向现网）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PRINTER_MAC` | `00:20:6b:b6:78:54` | 目标打印机 MAC；比较时去分隔符、转小写；非法值启动即告警并关闭发现 |
| `PRINTER_SCAN_ENABLED` | `true` | 关闭后完全使用 `PRINTER_URI`/`LPR_HOST` 静态配置（回滚开关） |
| `PRINTER_SCAN_SUBNET` | `auto` | `auto` = 由当前打印机 IP 推导 `/24`；也可显式 `192.168.10.0/24`；超过 1024 个地址直接拒绝扫描并告警 |
| `PRINTER_SCAN_PORT` | `631` | TCP 探测端口（IPP） |
| `PRINTER_SCAN_TIMEOUT` | `0.35` | 单 IP 连接超时（秒） |
| `PRINTER_SCAN_CONCURRENCY` | `128` | 并发探测数 |
| `PRINTER_SCAN_INTERVAL` | `300` | 周期巡检间隔（秒），最低 60 |
| `PRINTER_SNMP_COMMUNITY` | `public` | SNMP v2c community（仅局域网只读） |
| `PRINTER_SNMP_TIMEOUT` | `0.5` | SNMP 单次超时（秒） |

`printer_uri`/`lpr_host` 保留为“初始提示 + 发现失败时的回退值”，不再是唯一真相。

### 4.3 发现算法（`PrinterDiscovery.locate()`）

1. 解析网段：显式配置优先；`auto` 从“当前已知 IP（缓存 > 配置 URI）”取 `/24`，非法/超限则返回错误。
2. 并发 TCP 连接网段内所有主机 `PRINTER_SCAN_PORT`，收集 open 的 IP（`asyncio.open_connection` + `Semaphore` + `wait_for`）。
3. 对每个 open IP 依次：
   - SNMPv2c GET `1.3.6.1.2.1.2.2.1.6.1`，解析 `OCTET STRING` 六字节 MAC；与目标 MAC 全等则命中，`source="snmp"`，立即返回。
   - SNMP 失败/超时：IPP `Get-Printer-Attributes`，取 `printer-dns-sd-name` 值，解析末尾三段 `B6-78-54` 与目标 MAC 末 3 字节比较；命中则记录为候选，`source="ipp-dns-sd"`。
4. 若全 MAC 未命中但仅有一个后缀候选 → 采用并标记 `source="ipp-dns-sd"`；多个后缀候选 → 不采用，返回“歧义”错误（避免打错机器）。
5. 命中后写缓存并更新内存状态；未命中保留上次位置、记录错误与 `last_scan_at`。
6. 扫描受单一 `asyncio.Lock` 保护；并发请求合并为一次；强制刷新最小间隔 5 秒（防止打印失败风暴打爆网络）。

缓存文件：`data_dir / "printer_location.json"`，内容 `{ip, mac, source, discovered_at}`；写入用 `tmp + os.replace` 原子替换；读取失败按“无缓存”处理，不让服务崩。

### 4.4 运行节奏与失败自愈

- 启动（lifespan）：先读缓存（若有，立即可用于打印）→ 后台 `locate()`；失败按 `10s, 30s, 60s` 重试 3 次，之后交给周期巡检。
- 周期巡检：每 `PRINTER_SCAN_INTERVAL` 秒一次；仅当“当前 IP 不可达”或“距上次发现超过 2 个周期”时真正扫描，避免无意义流量。
- 状态接口失败：`await discovery.refresh()`（受 5 秒节流），成功后用新 IP 重试一次；仍失败才返回离线。
- 打印失败（`IppError`）：先 `refresh()`；若 IP 变了，用新 IP 重试 IPP 一次；仍失败再走 LPR；LPR 也失败才记 `failed`（历史语义不变）。

状态机：

```text
        启动
          │ 读缓存
          ▼
   ┌── resolved（有 IP，可打印） ──周期/失败──► locating
   │        ▲                                   │ 命中
   │        └───────────────────────────────────┘
   └── unresolved（无缓存且扫描失败）──周期──► locating
```

### 4.5 API 契约（向后兼容，只增字段）

`GET /api/printer/status`：

```json
{
  "name": "KONICA MINOLTA bizhub C368",
  "online": true,
  "state": "idle",
  "state_reasons": ["other-report"],
  "media_supported": ["iso_a4_210x297mm"],
  "sides_supported": ["one-sided", "two-sided-long-edge"],
  "printer_ip": "192.168.10.86",
  "printer_mac": "00:20:6b:b6:78:54",
  "discovery": {
    "ip": "192.168.10.86",
    "mac": "00:20:6b:b6:78:54",
    "source": "snmp",
    "discovered_at": "2026-12-18T12:40:00+08:00",
    "last_scan_at": "2026-12-18T12:40:00+08:00",
    "last_scan_ok": true,
    "last_scan_error": null
  },
  "checked_at": "2026-12-18T12:40:05+08:00"
}
```

离线仍为 HTTP 200：`{online:false, error, printer_ip, printer_mac, discovery, checked_at}`；`discovery` 在未发现时为 `null`。旧字段全部保留，前端可渐进升级。

发现状态只在 `GET /api/printer/status` 暴露；`GET /api/health` 响应保持不变（不新增字段、不改健康检查判定），避免破坏既有整字典断言与容器健康检查契约（captain 裁决 R1）。

### 4.6 前端状态卡

- 轮询：页面可见时每 **15s** 请求一次；`document.hidden` 时暂停；`visibilitychange` 恢复时立即刷新。组件卸载清理定时器。
- 准确性：
  - 成功后显示 `checked_at` 与“x 秒前更新”；
  - 连续 3 次请求失败时保留最后一次数据并标注“数据可能已过期 / 后端不可达”，不把旧数据伪装成实时；
  - 离线时展示后端 `error` 与最后已知 IP/MAC；
  - 展示 `discovery.source` 对应文案：`snmp`=“SNMP 按 MAC 发现”、`ipp-dns-sd`=“IPP 名称按 MAC 后缀匹配”、`config`=“静态配置”。
- 类型：`PrinterStatus` 增加可选 `printer_ip` / `printer_mac` / `discovery` 字段；离线分支同样可选，保持判别联合可编译。
- 视觉沿用现有卡片与 `lucide-vue-next` 图标，不新增设计体系。
- 更新日志 `src/data/changelog.ts` 增加一条“说人话”的版本说明（收益优先、破坏性变更置顶规则不变）。

### 4.7 部署与编排

- 根目录聚合入口：把根 `docker-compose.yml` 从软链接改为**真实文件**（内容以现有编排为基础，`build.context` 相对仓库根：`./KONICA_MINOLTA_bizhub_C368`、`./print_server_vue`），新增根 `.env.example`（仅键名/示例值）。
- 子仓库后端保留 `docker-compose.yml.example`（仅“如何接入根聚合编排”的只读样例），删除可独立启动的 `docker-compose.yml`；前端不新增 Compose 入口。
- 明确事实（需用户知悉）：工作区根目录**不是 Git 仓库**，根级聚合文件无法进入子仓库版本历史；本次按用户规范落盘并在部署文档写明来源与漂移检查方式（`diff` 样例），是否新建“仅部署文件”的根仓库由用户决定。
- backend 保持 bridge（不加 host 网络）；`PRINTER_*` 通过根 `.env`/环境变量注入；secrets 不入镜像/Compose 明文。

### 4.8 测试策略（TDD）

后端单测（`pytest`，不触真机）：

1. `network_scan`：给定假连接函数，返回 open 集合；并发/超时/上限分支。
2. `snmp_mac`：固定 BER 响应字节 → 解析出 MAC；超时/错误响应返回 None；编码请求可被自身解析器往返。
3. `discovery`：全 MAC 命中、仅后缀命中、后缀歧义、未命中、缓存读写、`auto` 网段推导、非法 MAC、节流、并发合并。
4. `printer_api`：在线响应含 `printer_ip/printer_mac/discovery`；离线时触发一次 refresh 且返回最后已知位置；refresh 抛错不 500。
5. `prints_api`：IPP 失败→IP 变化→用新 IP 重试成功；新 IP 仍失败→LPR 兜底；记录语义不变。
6. 现存用例必须全绿，不改既有断言语义。

前端：`npm run build`（含 `vue-tsc`）+ Playwright：拦截 `/api/printer/status` 返回不同状态，断言轮询后 UI 更新、离线文案、陈旧标记。

验证与对抗：

- 验证成员独立注入 2 个缺陷（如：把 MAC 比较改成前缀比较、把离线刷新删掉），确认目标测试变红后还原；
- 真机只读 e2e：`PRINTER_DISCOVERY_E2E=1` 时对现网 `/24` 扫描并断言发现 `00:20:6b:b6:78:54`，不打印；
- 干净环境根目录 `podman-compose config` + `down`/`build`/`up -d --force-recreate`，检查两容器 healthy 与 `/api/printer/status` 真机响应。

### 4.9 安全

- 不新增依赖；SNMP 只读、community 走环境变量，默认值不构成密钥。
- backend 仍非 root、无 host 网络、无 Docker socket/宿主敏感目录挂载。
- 根 `.env` 不入镜像、不入任何仓库；`.dockerignore` 继续排除 `.env`、`.git`、`node_modules`。
- 扫描仅限配置网段与固定端口，长度上限 1024，避免被用作任意网段探测器。

## 5. 风险与回滚

| 风险 | 影响 | 缓解 |
|---|---|---|
| 打印机 SNMP 被关闭 | 退化为 3 字节后缀匹配，极端情况下歧义 | 歧义时拒绝切换并告警，保留上次 IP；文档给出开启 SNMP 的替代 |
| 扫描网段推导错误 | 发现失败 | `PRINTER_SCAN_SUBNET` 显式覆盖；启动日志打印实际扫描网段 |
| 断电后打印机比后端更晚上线 | 启动发现失败 | 后台 3 次退避重试 + 周期巡检；打印/状态失败再触发 |
| 周期扫描带来轻微流量 | 每 5 分钟约 254 次 SYN + 若干 SNMP 包 | 仅在前述条件触发；间隔可调；开关可关 |
| 根级 Compose 未纳入 Git | 换机克隆后需手工恢复根文件 | 部署文档写明；根 `.env.example` 与后端样例同步；用户可决定是否建根仓库 |
| 回滚 | 需要恢复静态 IP 行为 | `PRINTER_SCAN_ENABLED=false` 即回退；镜像可回滚旧 commit |

## 6. 待用户确认的假设（批准即视为接受）

1. 目标 MAC 固定为 `00:20:6b:b6:78:54`（.86），不自动在多台同型号打印机间猜测。
2. 根目录聚合 Compose 落盘为真实文件，但它不在任何 Git 仓库中（工作区根无 `.git`）；如需版本化，后续单独建“部署仓库”。
3. 扫描间隔默认 5 分钟，前端轮询 15 秒；均可环境变量/代码常量调整。
4. 前端不新增单测框架（不引入 vitest 等新依赖），以 `vue-tsc` + Playwright 覆盖。
