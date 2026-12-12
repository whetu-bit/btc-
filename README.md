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

双击 stop.bat。按两级定位，且只终止 python 进程：

1. 读取 data\app.pid，校验为 python.exe 后终止（含子进程）。
2. 兜底扫描 8000 端口监听进程，同样校验为 python.exe 后终止。

不会终止非 python 进程，也不会误杀其它项目的 python 进程。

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
