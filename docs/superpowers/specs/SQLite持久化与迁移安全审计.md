# SQLite 持久化与既有数据安全迁移审计

> 范围：后端仓库 `KONICA_MINOLTA_bizhub_C368`。仅审计与加固「SQLite 持久化 + 既有数据安全迁移」，不改 API/配置/模型/前端。

## 一、结论：系统已经是 SQLite

用户原始诉求是「持久化数据调整成 sqlite 储存，已有数据需要安全迁移」。核查后确认**持久化早已是 SQLite，无需从其它存储迁入**：

- `app/repository/jobs.py` 用标准库 `sqlite3`，`_SCHEMA` 建 `jobs` 表，`PRAGMA journal_mode=WAL`，库文件路径 `default_db_path() = settings.data_dir / "print_server.db"`。
- 历史 CRUD 全走该仓储：`insert_job` / `create_upload_record` / `update_job_for_print` / `list_jobs` / `job_stats`。
- `git log -S'history.json'` / `-S'jobs.json'` 均无结果 → 不存在被替换的 JSON 持久化历史。
- 生产库 `/home/ruanfumin/docker/print_server/print_server.db`（只读核查）已是 WAL，schema 已含 `upload_id`、`sheets`；33 行（pending 13 / submitted 20）→ 生产已完成过一次迁移。

## 二、还有哪些「持久化数据」不在 SQLite

逐项核查，**没有应纳入 SQLite 却仍散落在外的业务数据**：

| 候选 | 证据 | 判定 |
| --- | --- | --- |
| `uploads/*.name` 原始文件名副本 | `app/api/uploads.py` 上传时即 `create_upload_record` 把 `file.filename` 写入 `jobs.filename`（第 99 行）；`.name`（`stored_filename()`）只是文件系统回退副本，唯一读点 `app/api/prints.py:103` 的 `payload.filename or stored_filename(...) or upload_id`；受 `app/services/cleanup.py` 30 天清理 | 已在库，`.name` 是可再生的回退副本，**不入库** |
| 待打印状态 / 任务队列 | 就是 `jobs` 表的 `status='pending'` 行；上传即写记录、打印时按 `upload_id` 刷新 | 已在库 |
| 配置 | `app/config.py` 用 pydantic-settings 读环境变量，无配置文件写入 | 无持久化需求 |
| 前端 localStorage | 前端源码不在本仓库（无 ts/vue/jsx/index.html） | 不属本任务域 |

## 三、既有迁移的安全缺口（真实，有证据）

既有迁移：`init_db` 用 `PRAGMA table_info` 检查缺列 → `ALTER TABLE ADD COLUMN` → `_backfill_sheets()` 回填 `sheets`。已具备：幂等（`CREATE TABLE IF NOT EXISTS` + 缺列检查 + 回填条件 `sheets=0`）、空库处理（建表含全部列）、损坏库 fail-fast、老数据保留。

真实缺口三项：

1. **并发启动重复 ALTER**：缺列检查与 ALTER 之间无写锁，多进程/多线程同时启动会双重 `ALTER` → `duplicate column name: upload_id`。
2. **DDL 非原子**：补列与回填不在同一事务，中途失败会留下「只加了一半列」的库。
3. **迁移前无备份**：直接改存量库，出问题无法回退到迁移前状态。

接受的「非缺口」（YAGNI，不为改而改）：外键/索引（计数用 COALESCE 已保证正确、无跨表关系）、schema 版本表（现有 `table_info` 驱动迁移对本规模足够）、WAL 检查点（SQLite 自动管理，无需手工干预）。

## 四、加固方案（最小修复）

- `init_db` 全程包在 `BEGIN IMMEDIATE` 写事务内：写锁串行化并发启动（缺口 1）；事务使「备份 + 补列 + 回填」原子提交，异常整体回滚（缺口 2）。
- 新增 `_backup_before_migration(db_path)`：首次迁移前把库一致性快照写到 `<db>.bak`，已存在则不覆盖（保留最初快照），可回退（缺口 3）。
  - 关键点：backup 必须用**独立连接**。曾用持有写锁的迁移连接调 `conn.backup()` → SQLite 等待自身读锁而死锁（faulthandler 定位栈停在 `jobs.py` 的 backup 调用）。独立连接读到的是未提交的迁移 DDL 之前的已提交数据，即迁移前状态。
- `sqlite3.connect(..., timeout=30)` 让并发写锁等待有界。

## 五、测试与验证（TDD）

先写 3 个失败测试（RED），再实现（GREEN）：

- `test_init_db_rolls_back_all_ddl_on_failure`：monkeypatch `_backfill_sheets` 抛错，断言两列均未加、老数据仍在。
- `test_init_db_backs_up_before_migration`：断言 `.bak` 存在且为迁移前 schema + 数据。
- `test_init_db_concurrent_is_idempotent`：6 线程 Barrier 并发 `init_db`，断言无异常、schema 完整、数据不丢。

验证命令与结果（在仓库根，`.venv/bin/python`）：

- `pytest tests/test_jobs_migration.py -q` → `5 passed`，退出码 0。
- `pytest -q`（全量）→ `127 passed, 1 skipped`，退出码 0（仅 1 条 Starlette/httpx 环境弃用告警，与本次改动无关）。

## 六、仍需 lead 注意

- 本次未改生产库（全程只读核查），生产已完成迁移，本次加固只对「尚未迁移的存量库」生效；生产升级路径仍由 lead 统一执行。
- `git status` 中的 `app/api/history.py`、`tests/test_history_api.py` 改动不在本任务写入范围内，非本任务所为（共享 workspace 的并行任务）。
- 未做 git commit / merge / push，由 lead 统一处理。
