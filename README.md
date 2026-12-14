# BTC AI 行情研究助手

本地运行、单用户、零付费依赖的 BTC 行情研究辅助系统。当前处于**阶段 0：项目骨架与运行基础**。

- 需求文档：PRD.md（v1.4，已确认为第一版开发基线）
- 技术方案：ARCHITECTURE.md（v1.3，对应 PRD v1.4）

## 技术栈

- 后端：Python 3.12 + FastAPI + uvicorn
- 数据库：SQLite（标准库 sqlite3，WAL 模式）
- 前端：原生 HTML / CSS / JavaScript（ES Modules）
- 定时：APScheduler（后续阶段启用）
- AI：统一 Provider 接口，默认 Ollama（后续阶段启用）

不引入 Docker、Redis、ORM、消息队列、前端构建工具。

## 目录结构

    行情研究助手/
    ├─ PRD.md                 需求文档
    ├─ ARCHITECTURE.md        技术方案
    ├─ README.md              本文件
    ├─ requirements.txt       Python 依赖
    ├─ .env.example           环境变量样例
    ├─ run.py                 启动入口（写 pid 文件 + uvicorn）
    ├─ start.bat              一键启动
    ├─ stop.bat               一键关闭
    ├─ app/
    │  ├─ main.py             FastAPI 入口与 /health
    │  ├─ config.py           配置加载
    │  ├─ api/                路由层（后续阶段）
    │  ├─ services/           业务服务层（后续阶段）
    │  ├─ dao/db.py           SQLite 连接与初始化
    │  ├─ models/             数据结构（后续阶段）
    │  ├─ providers/          可替换适配器（后续阶段）
    │  └─ utils/logger.py     日志系统
    ├─ web/
    │  ├─ index.html          前端空壳页
    │  ├─ css/style.css       深色主题
    │  └─ js/app.js           健康检查与状态展示
    ├─ data/                  运行期数据（git 忽略）
    └─ logs/                  日志（git 忽略）

## 环境准备

使用便携版 Python，不修改系统环境变量：

- 解释器：C:\_EAgent\tools\python312\python.exe（Python 3.12.8）
- 重装依赖：

    C:\_EAgent\tools\python312\python.exe -m pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/

start.bat 自动使用上述路径；路径不存在时回退到 PATH 中的 python。

## 配置

复制 .env.example 为 .env 后按需修改（.env 已被 git 忽略）：

| 变量 | 默认 | 说明 |
|---|---|---|
| APP_NAME | BTC Research | 应用名 |
| HOST | 127.0.0.1 | 监听地址，默认仅本机 |
| PORT | 8000 | 端口 |
| RELOAD | false | 开发热重载 |
| TZ | Asia/Shanghai | 时区 |
| LOG_LEVEL | INFO | 日志级别 |
| LOG_RETENTION_DAYS | 14 | 日志保留天数 |
| DB_PATH | ./data/btc_research.db | 数据库路径 |

## 启动

双击 start.bat。脚本会：

1. 检查 data\app.pid 对应进程是否存活，已运行则直接打开浏览器。
2. 检查 8000 端口占用，被占用则提示退出，不强行启动。
3. 后台最小化启动 run.py，最多等待 30 秒至端口就绪。
4. 就绪后自动打开 http://127.0.0.1:8000/

手动启动（调试）：

    cd C:\Users\wanghe\Desktop\行情研究助手
    C:\_EAgent\tools\python312\python.exe run.py

## 访问

- 首页：http://127.0.0.1:8000/
- 健康检查：http://127.0.0.1:8000/health
- 接口文档：http://127.0.0.1:8000/docs

/health 返回示例：

    {
      "status": "ok",
      "app": "BTC Research",
      "version": "0.1.0",
      "uptime_seconds": 12.3,
      "database": { "ok": true, "path": "...", "schema_version": "1" }
    }

## 关闭

双击 stop.bat。关闭遵循「身份确认 → 优雅关闭 → 超时强杀」三步：

### 1. 身份确认（防止误杀）

每个候选进程（pid 文件中的 PID、以及 8000 端口监听者）都必须通过身份校验，判定条件为**同时满足**：

- 进程名为 `python.exe`；
- 进程命令行包含本项目 `run.py` 的**绝对路径**（`scripts/proc_identity.ps1` 实现）。

任一条件不满足即判定「非本项目进程」，输出 `[WARN] PID xxx is not this project. Skipped.`，**不终止该进程**。

`start.bat` 同样使用该校验：pid 文件存在但指向其他 Python 进程时，输出 `[WARN] Stale pid file ...`，删除陈旧 pid 文件后正常启动，不会误判为「本项目已在运行」。

### 2. 优雅关闭

确认身份后，调用本机 `POST /admin/shutdown`（需 `data/stop.token` 中的一次性令牌，仅接受 127.0.0.1 / ::1），触发 uvicorn `should_exit`：

- FastAPI `lifespan` 正常执行关闭流程；
- 数据库执行 `wal_checkpoint(TRUNCATE)`，不留 `-wal` / `-shm` 残留；
- `run.py` 的 `finally` 删除 pid 文件与令牌文件；
- 最长等待 20 秒。

### 3. 超时强杀

若 20 秒内未退出，**再次校验身份**（防止 PID 复用）后才强制终止；强杀后再次确认进程是否已退出，若仍存活则输出 `[ERROR] Forced kill did not terminate PID xxx.` 且 `stop.bat` 返回非零退出码，不会误报 `[OK] Stopped.`。

### 结果说明

- 本项目正常关闭：输出 `[OK] Stopped.`
- 没有本项目实例：输出 `[INFO] No running instance of this project.`
- 8000 端口被占用：`start.bat` 输出占用 PID 与进程名并以 exit=1 拒绝启动（仅陈述事实，不断言归属）；`stop.bat` 经身份校验后提示跳过，不会终止该进程。
## 运行期文件

| 路径 | 说明 | 是否入库 |
|---|---|---|
| data/btc_research.db | SQLite 数据库 | 否 |
| data/app.pid | 运行中进程号 | 否 |
| logs/app.log | 按天滚动日志 | 否 |
| .env | 本地配置 | 否 |

## 当前范围

阶段 0 仅包含：项目骨架、FastAPI /health、SQLite 自动初始化、前端空壳、配置与日志、启停脚本。

不包含：Binance 行情采集、指标计算、背离识别、规则分析、异动监测、AI 调用、博主监控、定时报告。

## 衍生品数据（Phase 2A）

已接入 Binance USD?-M 公开接口的衍生品数据，独立于 K 线采集运行。

### 指标与口径

| metric_type | 接口 | 周期 | 含义 | 需 API Key |
|---|---|---|---|---|
| `open_interest` | `/futures/data/openInterestHist` | 5m | 未平仓合约（币数量 + USD 价值），`ts` 为周期结束时间 | 否 |
| `funding_rate` | `/fapi/v1/premiumIndex` | 轮询 60s | 最新 Funding Rate；`ts` = `next_funding_time`；另返回 mark/index price | 否 |
| `global_long_short_account_ratio` | `/futures/data/globalLongShortAccountRatio` | 5m | 全市场**账户数**多空比，`ratio_scope=account` | 否 |
| `top_long_short_account_ratio` | `/futures/data/topLongShortAccountRatio` | 5m | 顶级交易员**账户数**多空比，`ratio_scope=account` | 是 |
| `top_long_short_position_ratio` | `/futures/data/topLongShortPositionRatio` | 5m | 顶级交易员**持仓量**多空比，`ratio_scope=position` | 是 |

三种多空比严格分开存储、分开返回，`metric_type` 与 `ratio_scope` 明确标注，不合并、不混淆。

### 配置

`.env` 中可选项：

| 变量 | 默认 | 说明 |
|---|---|---|
| `BINANCE_API_KEY` | 空 | 仅顶级交易员两个接口需要；只需读权限。未配置时这两项标 `no_api_key`，其余照常。Key 只用于请求头，不写日志、不入库、不进 Git。 |
| `DERIV_POLL_STATS_SEC` | 300 | OI / 多空比轮询间隔（秒） |
| `DERIV_POLL_FUNDING_SEC` | 60 | Funding Rate 轮询间隔（秒） |
| `DERIV_PERIOD` | 5m | OI / 多空比统计周期 |

### 接口

`GET /api/market/derivatives`

每个 metric 独立返回 `status_kind`，取值：

- `ok`：最近一次请求成功且拿到数据
- `empty_cycle`：请求成功但该周期无数据（非错误），保留上一有效快照
- `request_error`：请求失败，`missing=true` 并保留 `last_success_at`
- `no_api_key`：需要 API Key 但未配置，`missing=true`，独立标记

`missing=true` 时不伪造数据；单个 metric 失败不影响其他 metric 与 K 线采集。

### 限频说明

本地 `TokenBucket` 只做进程内节流（保守 5 次/秒），**不等同于 Binance IP 级限频保护**。真实 IP 限频由服务端强制；实际采集频率远低于接口上限。
