# BTC AI 行情研究助手 — 技术方案（ARCHITECTURE）

- 文档版本：v1.3（第一版开发基线同步版）
- 对应 PRD：PRD.md v1.4（已确认，第一版开发基线）
- 项目性质：个人使用的开源工具（非商业产品）。开发优先保证实际功能、数据准确性与运行稳定性，避免过度工程化。
- 文档范围：技术栈、整体架构、目录结构、数据库初步设计、AI 触发机制、行情采集方案、开发顺序、风险。**不含代码实现**。
- 标注约定：`已验证` / `待验证` / `高风险待验证`。未验证的能力不当作既成事实。

---

## 0. 前置：PRD 技术矛盾与处理

| 编号 | 矛盾 | 处理 |
|---|---|---|
| C1 | M10 定时报告与 M5 定时分析都可能按时间触发 AI | **M10 只生成/保存报告；AI 是否调用由 M5 触发调度统一裁决**。M10 生成报告时向调度器"请求一次分析"，调度器按冷却/去重决定是否调 AI，无 AI 则用规则结果。 |
| C2 | M6 不指定模型 vs M5 需要冷却/触发逻辑 | 触发与冷却是**调度层**逻辑，与模型无关。调度层先实现，模型用适配器接口占位，后接 Ollama。 |

**结论**：两条矛盾均不影响架构，按上述边界落地。

---

## 一、技术栈选择

| 层 | 选择 | 理由 | 状态 |
|---|---|---|---|
| 前端 | 原生 HTML + CSS + JavaScript（ES Modules） | 个人工具、四页面、无需构建链；零依赖、零打包、改完刷新即生效；满足"未来可换 Vue/React"——前后端只通过 REST/WS 通信，换前端不动后端 | 已验证（技术成熟） |
| 行情图表 | TradingView Lightweight Charts | PRD 指定；开源免费、体积小、专为金融K线设计 | 已验证 |
| 后端 | Python + FastAPI | PRD 指定；异步、自带 OpenAPI 文档、WebSocket 支持好；生态成熟 | 已验证 |
| 数据库 | SQLite（WAL 模式） | 单用户本地、零运维、单文件易备份；WAL 支持读写并发，够个人用 | 已验证 |
| 数据访问 | 标准库 sqlite3 + 独立 DAO 层 | 不引入 ORM，减少复杂度；DAO 层隔离 SQL，满足"前端不依赖库结构" | 已验证 |
| 指标计算 | pandas + NumPy | PRD 指定；向量化计算、可独立单测 | 已验证 |
| 定时任务 | APScheduler（BackgroundScheduler） | 轻量、进程内、支持 cron/interval；无需外部队列 | 已验证 |
| AI 接口 | 统一 `AIProvider` 适配器接口；默认 Ollama（`/api/chat`），预留云端适配器 | 解耦模型；Ollama 本地免费；接口先定，模型后选 | Ollama 接口 `已验证`；具体模型能力 `待验证` |
| 通知 | Windows Toast（`win10toast`/`winotify` 二选一）+ 网页通知中心 | 本地零成本；网页通知中心兜底 | `待验证`（库在 Win10/11 的兼容性需实测，属实现期验证项） |
| 进程托管 | start.bat / stop.bat +（可选）Windows 计划任务 | 简单可靠；计划任务实现开机自启与后台常驻 | `已验证` |
| 配置 | `.env` + 数据库内设置表 | 敏感项走 .env，用户可调项入库 | 已验证 |
| 日志 | 标准库 logging（按天滚动） | 零依赖 | 已验证 |

**不引入**：Docker、Redis、消息队列、ORM、前端构建工具、微服务——均超出个人工具所需。

---

## 二、整体架构

### 2.1 分层与模块职责
```text
┌────────────────────────── 前端（浏览器）──────────────────────────┐
│  行情首页 / 视频情报 / 分析报告 / 设置中心                          │
│  只做展示与交互：调用 REST 取数、订阅 WS 收实时价、渲染图表          │
│  不做指标计算、不直连数据库                                        │
└───────────────┬───────────────────────────────┬───────────────────┘
                │ REST（查询/配置/操作）         │ WebSocket（实时行情推送）
┌───────────────▼───────────────────────────────▼───────────────────┐
│                        API 层（FastAPI 路由）                       │
│  仅做参数校验与调用编排，不写业务逻辑                               │
└───────────────┬───────────────────────────────────────────────────┘
                │
┌───────────────▼───────────────────────────────────────────────────┐
│                          业务服务层                                │
│  MarketService    行情采集/补齐/去重                                │
│  IndicatorService 指标计算（纯函数，可单测）                        │
│  DivergenceService 背离识别                                        │
│  AnalysisService  规则综合分析（不依赖 AI）                         │
│  AnomalyService   异动监测（轻量规则，产事件）                      │
│  TriggerService   AI 触发调度（开关/冷却/去重，决定是否调 AI）       │
│  AIService        AI 调用（经 Provider 适配器）                     │
│  BloggerService   博主管理 + 平台适配器（YouTube/Bilibili）         │
│  SubtitleService  字幕获取（自动）/导入（手动）                     │
│  ReportService    报告生成与补生成                                  │
│  NotifyService    桌面 + 网页通知                                   │
│  SettingsService  配置读写                                          │
└───────────────┬───────────────────────────────────────────────────┘
                │ 仅通过 DAO
┌───────────────▼───────────────────────────────────────────────────┐
│                   数据访问层 DAO（SQLite）                          │
│  每张表/聚合一个 DAO，SQL 只出现在这一层                            │
└───────────────┬───────────────────────────────────────────────────┘
                │
┌───────────────▼───────────────────────────────────────────────────┐
│                     SQLite（单文件，WAL）                           │
└───────────────────────────────────────────────────────────────────┘

旁路：APScheduler 定时器 → MarketService 同步 / TriggerService 定时分析 / ReportService 定时报告
外部：Binance（REST+WS）、YouTube RSS、Bilibili 公开接口、Ollama
```
### 2.2 模块间通信规则

- **统一数据结构**：模块间传 dict/dataclass（如 `Kline`、`IndicatorSet`、`Signal`、`AnomalyEvent`、`TriggerDecision`、`Subtitle`、`Report`），不传 ORM 对象或 SQL 行。
- **单向依赖**：API → Service → DAO → DB。Service 之间允许调用，但**采集/指标/规则/AI 互不反向依赖**。
- **采集与 AI 解耦**：`AnomalyService` 只产 `AnomalyEvent`；`TriggerService` 读事件 + 配置，产 `TriggerDecision`；`AIService` 只被 `TriggerService` 调用。AI 不可用不影响采集与规则。
- **前端不依赖库结构**：DAO 结果经 Service 转为固定响应结构，前端只认 API 契约。
- **平台可替换**：`BloggerService` 通过 `PlatformAdapter` 接口（`fetch_latest`、`resolve_id`）对接 YouTube/Bilibili；`AIService` 通过 `AIProvider` 接口对接 Ollama/云端。

### 2.3 关键数据流

1. **行情流**：Binance WS/REST → MarketService → DAO 存 K 线 → IndicatorService 计算 → 缓存/API → 前端图表。
2. **异动流**：新 K 线/指标 → AnomalyService 规则判定 → 命中产 `AnomalyEvent` → 存库 + NotifyService 通知 → TriggerService 裁决 → 必要时 AIService。
3. **报告流**：APScheduler/手动 → ReportService 汇总行情+指标+背离+规则+AI(若有) → 存库 + 通知。
4. **博主流**：APScheduler → BloggerService 拉更新 → 去重存视频 → SubtitleService 取/导字幕 → AIService 总结 → 存观点 + 通知。

---

## 三、项目目录结构
```text
行情研究助手/
├─ PRD.md                     需求文档
├─ ARCHITECTURE.md            本文档
├─ README.md                  使用与部署说明
├─ requirements.txt           Python 依赖
├─ .env.example               环境变量样例（不含密钥）
├─ start.bat                  一键启动
├─ stop.bat                   一键关闭
│
├─ app/                       后端主包
│  ├─ main.py                 入口：创建 FastAPI、挂载路由、启动调度器
│  ├─ config.py               配置加载（.env + 默认值）
│  ├─ scheduler.py            APScheduler 任务注册（同步/监测/定时分析/报告）
│  │
│  ├─ api/                    API 层（只做校验与编排）
│  │  ├─ market.py            行情/K线/指标查询
│  │  ├─ analysis.py          规则分析/背离/触发分析
│  │  ├─ blogger.py           博主增删改查、视频、字幕
│  │  ├─ report.py            报告列表/生成
│  │  ├─ settings.py          设置读写
│  │  ├─ notify.py            通知中心
│  │  └─ ws.py                WebSocket 实时行情
│  │
│  ├─ services/               业务服务层
│  │  ├─ market_service.py
│  │  ├─ indicator_service.py     纯计算，可单测
│  │  ├─ divergence_service.py
│  │  ├─ analysis_service.py      规则综合分析
│  │  ├─ anomaly_service.py       异动规则→事件
│  │  ├─ trigger_service.py       触发调度（开关/阈值/冷却/去重）
│  │  ├─ ai_service.py
│  │  ├─ blogger_service.py
│  │  ├─ report_service.py
│  │  ├─ notify_service.py
│  │  └─ settings_service.py
│  │
│  ├─ providers/              可替换适配器
│  │  ├─ market/              binance_spot.py / binance_futures.py（同接口）
│  │  ├─ ai/                  base.py / ollama.py /（预留 cloud.py）
│  │  ├─ platform/            base.py / youtube.py / bilibili.py
│  │  └─ subtitle/            base.py / auto_youtube.py / auto_bilibili.py / manual.py
│  │
│  ├─ dao/                    数据访问层（SQL 只在此层）
│  │  ├─ db.py                连接/建表/迁移
│  │  ├─ kline_dao.py
│  │  ├─ indicator_dao.py
│  │  ├─ anomaly_dao.py
│  │  ├─ analysis_dao.py
│  │  ├─ blogger_dao.py
│  │  ├─ video_dao.py
│  │  ├─ subtitle_dao.py
│  │  ├─ report_dao.py
│  │  ├─ notify_dao.py
│  │  └─ settings_dao.py
│  │
│  ├─ models/                 数据结构定义（dataclass/TypedDict）
│  │  └─ entities.py
│  │
│  └─ utils/                  日志、时间、限频、重试等工具
│     ├─ logger.py
│     ├─ rate_limiter.py
│     └─ retry.py
│
├─ web/                       前端（静态）
│  ├─ index.html              行情首页
│  ├─ videos.html             视频情报
│  ├─ reports.html            分析报告
│  ├─ settings.html           设置中心
│  ├─ css/                    样式（深色主题）
│  ├─ js/                     页面逻辑 + api 封装 + 图表封装
│  └─ assets/                 图标等
│
├─ content/                   静态内容
│  └─ indicator_help/         指标说明（JSON/Markdown，便于扩充）
│
├─ data/                      运行期数据
│  └─ btc_research.db         SQLite
│
├─ logs/                      日志
└─ tests/                     单元测试（指标、背离、触发调度、限频）
```
**说明**：目录体现"采集/指标/规则/AI/博主/报告解耦"与"换前端不改后端"；`providers/` 是唯一需要替换数据源或模型的地方。

---

## 四、数据库初步设计（概念级，非最终建表）

> 本阶段只给"存什么 + 表间关系"，具体字段类型与索引在实现阶段确定。

### 4.1 数据分类

| 类别 | 表（概念名） | 说明 |
|---|---|---|
| 行情 | `kline` | 现货/合约、各周期 K 线；唯一键 (market, symbol, interval, open_time) 去重 |
| 行情 | `trade_delta` | 主动买卖量（供 CVD）：按市场（spot/futures）**分行存储**，单根 K 线 `delta = active_buy_vol - active_sell_vol`；含 `precision`(kline/tick)、区间、完整性标记；**唯一键 (market, symbol, interval, open_time, precision)**，确保现货/永续与 kline/tick 互不覆盖 |
| 行情 | `derivative_snapshot` | OI、Funding Rate、多空账户比（按时间点） |
| 指标 | `indicator_snapshot` | 各周期指标计算结果（RSI/MACD/OBV/量均/OI变化率等） |
| 信号 | `divergence_signal` | 背离信号：类型、周期、两价格拐点、两指标拐点、确认状态 |
| 异动 | `anomaly_event` | 异动事件：规则名、触发值、阈值、时间、是否已通知 |
| 触发 | `trigger_log` | 每次 AI 触发裁决：来源(定时/异动/手动)、是否调用AI、原因、冷却状态 |
| 分析 | `analysis_result` | 规则/AI 分析结果（含来源标记：rule/ai）、结论、8要素 |
| 博主 | `blogger` | 平台、平台ID、链接、备注、状态、最后检查时间 |
| 视频 | `video` | video_id、博主、标题、发布时间、链接；唯一键去重 |
| 字幕 | `subtitle` | 视频、来源(auto/manual)、内容、语言、完整性标记 |
| 观点 | `opinion` | 视频、核心观点、多空倾向、关键价格、预测周期、风险、AI时间 |
| 报告 | `report` | 类型(定时/手动/新视频)、生成时间、内容、是否成功（防重复生成） |
| 通知 | `notification` | 类型、内容、时间、已读状态 |
| 设置 | `settings` | 键值对：触发开关、阈值、冷却、报告时间、时区、Ollama 配置等 |

### 4.2 主要关系

- `blogger` 1—N `video`；`video` 1—N `subtitle`、1—1 `opinion`。
- `kline` 与 `indicator_snapshot` 按 (market, interval, time) 逻辑关联（不强制外键）。
- `divergence_signal`、`anomaly_event`、`trigger_log`、`analysis_result` 以时间关联，供报告汇总。
- `report` 汇总引用各分析结果（存快照，不依赖实时重算）。
- `settings` 为全局单例键值表。

### 4.3 设计原则

- 所有行情/信号表带 `source`、`updated_at`、`is_closed`(K线)、`completeness`(CVD/字幕) 字段，落实"不伪造数据"。
- 去重靠唯一键 + `INSERT OR IGNORE`。
- 报告与观点存快照，避免历史被后续数据改写。

---

## 五、AI 分析机制

### 5.1 总原则

- **采集与监测持续运行，AI 仅在满足条件时调用**。
- **TriggerService 是唯一调用 AIService 的入口**，其它模块不直接调 AI。
- 三种触发方式独立开关，互不影响。

### 5.2 定时触发

- 配置：开关 + 模式（固定时间点 或 固定间隔）+ 时间列表/间隔值。
- 执行：APScheduler 到点 → 调 `TriggerService.request(source='scheduled')`。
- 裁决：开关关 → 不调 AI（可仅生成规则分析）；开关开 → 进入冷却/去重判定。

### 5.3 异动触发

- 监测：`AnomalyService` 按"检测频率"用轻量规则扫描最新数据，命中产 `AnomalyEvent`（写库 + 通知）。
- 规则示例（可配）：涨跌幅超阈值、成交量放大倍数、OI 变化率、Funding 越界、RSI 越 70/30、MACD 交叉、背离出现。
- 裁决：`AnomalyEvent` → `TriggerService.request(source='anomaly', rule=...)` → 开关开 + 未冷却 + 未被重复规则拦截 → 调 AI。

### 5.4 手动触发

- 前端"立即分析" → `TriggerService.request(source='manual', force=True)`。
- 手动默认**跳过冷却**（用户主动要求），但仍记录 `trigger_log`；可在设置中选择"手动是否受冷却限制"。

### 5.5 冷却与去重（核心）
```text
request(source, rule, force=False):
    1. 读配置 mode_enabled[source]
       - scheduled / anomaly 关闭 → 拒绝（不调 AI），记录原因，结束
       - manual 且 force=True 且允许绕过 → 跳到第 4 步
    2. 同类异动去重检查（事件层去重窗，默认 15 分钟）
       - 同 rule 在 dedup_window 内已触发 → 拒绝（重复），记录，结束
    3. 全局 AI 冷却检查（AI 调用层，任意两次 AI 调用的最短间隔，默认 30 分钟）
       - now - last_ai_call_at < global_cooldown → 拒绝（冷却中），记录，结束
    4. 允许 → 调 AIService
    5. 更新 last_ai_call_at
    6. 写 trigger_log（是否调用、来源、原因、冷却状态）
```
- **两个机制职责不同，不可互相替代**：
  - **同类异动去重窗（默认 15 分钟）**：作用于同一异动规则的**事件层去重**，避免重复记录事件、重复通知、重复进入触发流程；窗口内同类异动仍被检测并记为"已去重"，但不重复触发。
  - **全局 AI 冷却（默认 30 分钟）**：作用于**AI 调用层**，限制任意两次 AI 调用之间的**最短间隔**，与异动类型无关。
  - 判定顺序：先过事件层去重窗，再过 AI 调用层全局冷却；任一不通过都不调用 AI，并分别记录不同原因。
- 两个参数互不复用，均来自 `settings` 表并可持久化修改。
- **不同规则可分别设阈值**；阈值、冷却、去重窗、各开关全部来自 `settings` 表并持久化。
- 每次裁决（无论是否调用 AI）都写 `trigger_log`，便于排查"为什么没分析"。

### 5.6 与报告的关系（解决矛盾 C1）

- `ReportService` 生成报告时，**不直接调 AIService**，而是调 `TriggerService.request(source='scheduled'|'manual')`。
- 若裁决拒绝，报告使用 `AnalysisService` 规则结果生成，并在报告标注"本次未调用 AI（原因：冷却/关闭/重复）"。
- 由此保证：定时报告与定时分析不会各自调一次 AI。

### 5.7 无 AI 时的行为

- `AIService` 不可用（未配置/超时/失败）→ 返回失败标记 → `TriggerService` 记录 → 报告/分析使用规则结果 → 前端提示"AI 增强不可用，当前为规则分析"。系统不阻塞。

---

## 六、行情数据采集方案

### 6.1 数据源与接口

| 数据 | 接口 | 状态 |
|---|---|---|
| 现货 K 线/价格 | `data-api.binance.vision`（REST + WS） | 已验证（公开只读） |
| 合约 K 线/价格 | `fapi.binance.com`（REST + WS） | 已验证（公开只读） |
| 逐笔成交（逐笔级 CVD） | `aggTrades` REST（现货/永续分别取） | 已验证（历史回溯有限，属免费受限；两市场分别累计，不混用） |
| K 线主动买卖量（K 线级 CVD） | K 线接口 `taker_buy_base_volume` 等字段 | 已验证（免费可行；覆盖长、精度低，须标注 precision=kline） |
| OI / Funding Rate / 多空账户比 | `fapi.binance.com` 公开端点 | 已验证（有粒度/频率限制） |
| 备用现货源 | CoinGecko Demo | 待验证（仅作降级兜底） |

### 6.2 更新频率

- **实时价**：WebSocket 逐笔/逐档推送，前端经后端 WS 转发。
- **K 线**：WS 推送当前未收盘 K 线；每次收盘后由 REST 校正一次，确保与官方一致。
- **历史同步**：启动时按周期各拉最近 N 根补齐；运行期定时（如 15m 周期每 5 分钟）增量拉取。
- **衍生品**：OI/Funding/多空比按接口自身更新频率轮询（默认 1–5 分钟，可配）。

### 6.3 断线重连

- WS 客户端带指数退避重连（如 1s→2s→4s…上限 60s），带心跳检测。
- 重连成功后立即 REST 补拉断线期间缺失 K 线。
- 重连事件写日志并通知中心（"行情连接已恢复"）。
- 连续失败超过阈值 → 标记"数据缺失"状态，前端显示，不伪造。

### 6.4 历史补齐与去重

- 以 `(market, symbol, interval, open_time)` 为唯一键，`INSERT OR IGNORE` 去重。
- 补齐逻辑：查询库中最大 `open_time` → 从该点+1 根开始 REST 拉取 → 写入。
- 启动时校验最近 K 线连续性，发现缺口自动回补。
- 区分 `is_closed`：未收盘 K 线实时更新同一行，收盘后置 `is_closed=1` 并停止更新。

### 6.5 限频处理

- 统一 `rate_limiter`：按接口 weight 预算做令牌桶，预留安全余量（如用 70% 额度）。
- 请求失败（429/418）→ 读取 `Retry-After` → 退避重试，不硬刷。
- 多接口请求串行化排队，避免突发。
- 所有限频参数集中配置，便于调整。

### 6.6 数据缺失处理

- 接口不可用/被限 → 该数据标记 `missing`，记录 `last_error`。
- 前端显示"数据缺失 + 最后成功时间"，**绝不填充假数据**。
- 恢复后自动补齐，并在通知中心记录恢复事件。
- **关机/休眠**：进程不运行期间停止采集；恢复启动后按库中最大 `open_time` 增量补采缺失 K 线，并明确"该时段未实时监控"；逐笔数据按滚动保留策略，超出保留期不再回溯。

**CVD 双精度实现约束**
- 历史区间优先用 K 线 `taker_buy_base_volume` 计算 K 线级 CVD；实时链路可叠加 aggTrades 提升为逐笔级。
- 两者在 `trade_delta.precision` 区分，接口与前端响应必须携带该字段；禁止把 kline 级标注为 tick 级。
### 6.7 CVD 计算口径（与 PRD M2 一致）

- 单根 K 线：`Delta_t = 主动买入成交量_t - 主动卖出成交量_t`
- 累计：`CVD_t = Σ(Delta_1..Delta_t)`
- 现货与永续**分别累计、分别展示，禁止混用**。
- `kline` 与 `tick` 是**两条独立的累计序列**：各自以自身最早一根有效已收盘 K 线为起点、初值 0，**不强制同一起点**，**禁止拼接成一条连续曲线**。
- 精度强制标注 `precision`：`kline`（K 线 `taker_buy_base_volume` 等字段计算）与 `tick`（由 `aggTrades` 聚合计算）。禁止把 `kline` 标注为 `tick`。
- `aggTrades` 是**聚合成交数据**，不等同于未经聚合的原始逐笔成交；对外表述统一为"基于聚合成交计算的逐笔级 CVD"。
- 前端提供精度切换，切换后分别展示各自的起始时间、数据完整性与 `precision` 标签。

### 6.8 异动默认阈值与冷却（与 PRD 第 13 节一致）

| 项 | 默认值 | 计算口径 |
|---|---|---|
| 价格涨跌幅 | abs(15m 涨跌幅) ≥ 1% | 最近一根已收盘 15m K 线 `(close-open)/open`，取绝对值，涨跌均触发 |
| 成交量放大 | ≥ 近 20 根同周期均值 2 倍 | 最近 20 根已收盘同周期 K 线成交量算术平均 |
| OI 变化率 | abs(OI 变化率) ≥ 3% | 相邻采样点 `(OI_t-OI_{t-1})/OI_{t-1}`，取绝对值，增减均触发 |
| 同类异动去重窗 | 15 分钟 | 同一异动规则的**事件层去重窗口**，避免重复记录事件/重复通知/重复进入触发流程（不用于限制 AI 调用间隔） |
| 全局 AI 冷却 | 30 分钟 | 限制任意两次 AI 调用之间的**最短间隔**，与异动类型无关 |

以上默认值均可在设置中修改或关闭，持久化于 `settings` 表。

---

## 六A、性能与资源设计要求（对应 PRD 第 8A 章）

> 目标值（不启用本地 AI）：内存 ≤ 1.5GB；空闲 CPU 平均 ≤ 3%；正常采集与规则监测 CPU 平均 ≤ 10%。AI 推理不计入。以下为实现层约束。**目标值不得仅凭估算宣称达标，必须以阶段 9 实测数据为准。**

### 6A.1 频率设置

- 行情采集：WS 实时接收当前未收盘 K 线；REST 增量同步按周期设定（如 15m 周期每 5 分钟），不做秒级轮询。
- 衍生品数据：按接口自身更新粒度轮询（默认 1–5 分钟），不得高于接口更新频率空拉。
- 指标计算：仅在新 K 线到达或收盘校正后触发，不按固定节拍重复计算。
- 异动检测：按配置的检测频率扫描最新数据（默认与采集节奏对齐），无新数据时跳过。
- 所有频率参数集中在 `settings`，避免硬编码与多处重复轮询。

### 6A.2 计算与数据库

- **增量计算**：IndicatorService 维护每个 (market, interval) 的滚动状态，仅对新增 K 线计算并追加 `indicator_snapshot`。
- **局部重算**：历史补齐/回填/口径变更时，只重算受影响区间的指标与信号，重算范围由最小受影响 `open_time` 起算。
- **批量写入**：DAO 使用事务 + 多行 `INSERT OR IGNORE` 批量落库，避免逐行提交。
- **查询限制**：API 分页/区间限定，禁止无上限全表扫描返回给前端。

### 6A.3 缓存上限

- 内存缓存（最新 K 线、最新指标、最近信号）均设**容量上限**与 TTL/淘汰策略，禁止无界字典累积。
- 缓存只缓存"最新窗口 + 必要历史窗口"，不回缓存全量历史。
- 前端不重复请求相同区间数据，后端对相同请求做短期结果缓存。

### 6A.4 事件循环与阻塞

- FastAPI 异步链路中禁止同步阻塞调用（同步 HTTP、重型 pandas 全量计算、大文件读写）。
- 重计算与历史补齐放入线程池/后台任务，分片执行并主动让出，避免长时间占用事件循环。
- AI 调用异步执行并带超时，不阻塞采集与规则监测链路。
- APScheduler 任务设置 `max_instances=1` 与 `coalesce=True`，防止任务堆积并发。

### 6A.5 长期运行稳定性

- 逐笔数据按可配置滚动保留清理，`trade_delta` 表规模可控。
- 日志按天滚动并限制保留份数，避免磁盘与句柄无限增长。
- 数据库 WAL 定期 checkpoint，避免 WAL 文件无限增长。
- 长跑自检：定时记录进程内存，发现持续单调增长时输出告警日志，便于定位泄漏。

## 七、开发顺序（可分阶段独立开发与测试）

> 原则：每阶段可独立运行、独立验收；前一阶段不被后一阶段阻塞。

### 阶段 0：项目骨架与运行基础
- **交付**：目录结构、FastAPI 骨架、SQLite 初始化、配置加载、日志、start.bat/stop.bat、`/health` 接口、前端空壳页面。
- **验收**：双击 start.bat 能启动，浏览器可访问首页（空壳），日志正常，数据库文件自动生成。

### 阶段 1：行情采集与 K 线展示
- **交付**：Binance 现货/合约 REST+WS 采集、去重补齐、限频、断线重连、K 线 API、前端 K 线图（4 周期切换）、最后更新时间与来源显示。
- **验收**：PRD 验收 #2、#3、#16、#17、#18；断网恢复能补齐；无重复记录。

### 阶段 2：技术指标计算
- **交付**：IndicatorService（RSI 6/14/24、MACD 12/26/9、CVD 现货/合约分列、量均、OBV、OI 变化率、Funding）、指标 API、前端指标区、指标单测。
- **验收**：PRD 验收 #4；抽样与主流软件口径一致；CVD 显示起始时间与完整性。

### 阶段 3：背离识别与规则综合分析
- **交付**：DivergenceService（已确认拐点、不重绘）、AnalysisService（8 要素 + 4 结论，区分客观/推测）、背离历史查询、前端信号区。
- **验收**：PRD 验收 #5、#6；未收盘不重绘；无 AI 也能出完整分析。

### 阶段 4：异动监测与 AI 触发调度
- **交付**：AnomalyService（轻量规则产事件）、TriggerService（开关/阈值/冷却/去重/trigger_log）、手动触发接口、设置项读写、指标说明「?」弹窗与内容文件。
- **验收**：PRD 验收 #7、#8、#9、#10、#19；冷却期内同类异动不重复调用；关闭异动触发后采集与监测仍运行。
- 说明：本阶段 AIService 可用**桩实现**（返回固定结构）验证调度逻辑，不依赖真实模型。

### 阶段 5：AI 增强接入（可选）
- **交付**：AIProvider 接口 + Ollama 适配器、AI 失败降级、前端 AI/规则来源标注。
- **验收**：PRD 验收 #20、#12（AI 部分）；关闭 Ollama 规则功能完整；AI 失败不阻塞。
- 说明：无独显时可只做桩与降级验证，模型后接。

### 阶段 6：博主监控与字幕（YouTube 先行）
- **交付**：BloggerService + YouTube 适配器（RSS 解析、@handle/链接解析、去重）、视频列表页、手动字幕导入、SubtitleService（自动/手动独立）、观点存储。
- **验收**：PRD 验收 #11、#14；重复检查不重复记录；自动字幕不可用手动可用。

### 阶段 7：Bilibili 监控（降级形态）
- **交付**：Bilibili 适配器（UID/空间链接解析、公开接口拉投稿、限频、失败状态）、Cookie 本地安全存储。
- **验收**：PRD 验收 #13；风控/失败有明确状态，不影响其它博主。
- 标注：自动字幕仍为 `高风险待验证`，本阶段不承诺。

### 阶段 8：定时报告与通知
- **交付**：ReportService（定时/手动/新视频、补生成不重复）、APScheduler 注册、NotifyService（Toast + 网页通知中心）、报告页。
- **验收**：PRD 验收 #15；错过恢复补生成且不重复；通知可回溯。

### 阶段 9：设置中心、UI 收尾与联调
- **交付**：完整设置页（触发策略、报告时间、时区、Ollama、通知、数据库管理）、深色主题统一、手机浏览器适配、README、运行测试与修复。
- **验收**：PRD 验收 #1、#16、#19 及全量回归；四模块可用、手机可读。
- **性能测试（对应 PRD 第 8A 章）**：
  - 完整行情采集 + 规则监测连续运行**至少 30 分钟**。
  - 用 `psutil` 采集本应用进程（含子进程）的内存占用与 CPU 占用，记录**平均值与峰值**；不为此引入额外复杂系统或监控平台。
  - 分别测试三种状态：**空闲**（无新数据）、**正常采集**（WS+REST 增量）、**历史补齐**（批量回填/局部重算）。
  - 输出实测结果表并与目标对比：内存 ≤ 1.5GB、空闲 CPU 平均 ≤ 3%、采集期 CPU 平均 ≤ 10%。
  - 未达标须给出原因分析与优化项，复测通过后方可判定阶段完成。

**说明**：阶段 0–4 构成"无 AI 也能完整跑"的核心 MVP；阶段 5 起为增强与扩展，可与 6–8 并行调整顺序。

---

## 八、潜在风险与替代方案

| 编号 | 风险 | 影响 | 替代/应对 | 状态 |
|---|---|---|---|---|
| T1 | Binance 在某些地区不可达 | 行情缺失 | 显示数据缺失；CoinGecko 降级（仅价格，无衍生品） | CoinGecko 待验证 |
| T2 | Binance 限频/封禁 | 采集中断 | 令牌桶+退避；降低频率；WS 优先 | 已验证机制可行 |
| T3 | aggTrades 历史回溯有限 | CVD 历史不完整 | 缩短区间 + 起始时间 + 完整性 + precision 标注；历史用 K 线级 CVD 兜底、实时可逐笔级；每市场以最早已收盘 K 线为起点、初值 0；现货/永续分别累计不混用；禁止 kline 冒充 tick | 已验证（限制存在） |
| T4 | Windows Toast 库兼容性（Win10/11、Python 版本） | 桌面通知失败 | 网页通知中心兜底；实现期实测后定库（winotify/win10toast） | 待验证 |
| T5 | Ollama 无独显性能差/不可用 | AI 增强缺失 | 规则兜底；桩实现验证调度；小模型或后接 | 待验证 |
| T6 | YouTube 字幕自动获取 | 摘要缺数据 | 手动导入兜底；自动模块可关 | 高风险待验证 |
| T7 | Bilibili 公开接口风控(-352) | 列表获取失败 | 降频/手动刷新；失败状态提示；不影响其它博主 | 高风险待验证 |
| T8 | 后端进程被关/休眠 | 任务中断 | 计划任务自启；错过的报告恢复后补生成 | 已验证机制 |
| T9 | SQLite 并发写 | 锁等待 | WAL 模式；单进程写入；DAO 串行化 | 已验证 |
| T10 | 免费 API/模型条款变更 | 功能失效 | Provider 适配器可切换；降级不阻塞 | 已验证架构支持 |
| T11 | 未收盘 K 线重绘 | 背离误报 | 仅用已确认拐点；收盘校正 | 已验证设计 |
| T12 | 异动频繁触发滥调 AI | 资源浪费 | 冷却+去重+独立开关+trigger_log 可查 | 已验证设计 |
| T13 | 第三方免费接口不保证永久可用（B 站/YouTube/Binance/字幕源） | 对应能力随时失效 | Provider 适配器可换源；失败显式"数据缺失"不伪造；字幕降级手动导入；通知降级网页通知中心；全部不引入收费依赖 | 已验证架构支持 |

**尚未验证项汇总（实现期必须实测）**：CoinGecko 降级、Windows Toast 库、Ollama 在本机可用性与模型、YouTube/Bilibili 自动字幕、Bilibili 公开接口稳定性与风控阈值。

---

## 九、需要你确认的关键决策

| # | 决策点 | 我的建议 | 备选 |
|---|---|---|---|
| K1 | 前端是否用原生 HTML/JS（不引入构建工具） | 是（个人工具、四页面、零构建） | Vue3/React（后期可换） |
| K2 | 数据访问是否用 sqlite3 + DAO（不引入 ORM） | 是（减复杂度） | SQLAlchemy（不必） |
| K3 | 通知库 | 实现期实测后在 winotify / win10toast 中二选一 | 仅网页通知中心 |
| K4 | AI 冷却默认值 | **已定**：全局 30 分钟、同类异动 15 分钟，均可改 | — |
| K5 | 异动默认阈值 | **已定**：15m 涨跌 ≥1%；成交量 ≥ 近 20 根同周期均值 2 倍；OI 变化率 ≥3%。均可改可关，口径见 PRD 第 13 节 | — |
| K6 | 手动触发是否受冷却限制 | 默认**不受**（force 跳过），可配置 | 受冷却限制 |
| K7 | 报告与 AI 调用的关系 | 报告只请求 TriggerService 裁决，不直接调 AI（见 C1） | 报告可强制调 AI |
| K8 | 历史数据保留期限 | **已定**：K 线/指标/报告/博主记录长期保存；逐笔数据滚动保留、期限可配 | 永久保留（不采用） |
| K9 | 后台常驻实现 | start.bat 前台运行 + 可选计划任务自启 | 仅手动启动 |
| K10 | 是否允许 YouTube 第三方 transcript 自动字幕 | 先做手动导入，自动标高风险待验证、默认关闭 | 默认开启尝试 |
| K11 | 开发阶段顺序 | 阶段 0–4 为无 AI 核心 MVP，5 起增强 | 你调整顺序 |
| K12 | 是否本机 localhost 即可 | **已定**：本地 Web、默认 localhost、单用户、不加鉴权 | 局域网访问需加简单口令（本期不做） |
| K13 | 后台常驻与休眠边界 | **已定**：支持 Windows 后台运行 + 开机启动；关机/休眠停止采集，恢复后增量补采，明确不保证实时监控 | — |
| K14 | 通知渠道优先级 | **已定**：Windows 系统通知优先，网页通知中心为补充 | — |

---

## 十、本方案明确不做（避免过度设计）

- 不引入 Docker / Redis / 消息队列 / 微服务 / ORM / 前端构建链。
- 不做多用户、权限、账号、商业化。
- 不做交易与下单。
- 不在本阶段写代码、装依赖、建项目文件（仅方案文档）。

---

## 十一、文档间一致性说明

- 本方案完全对齐 PRD v1.4 的 M1–M14 与 20 条验收标准，未新增 PRD 之外功能。
- 唯一新增为"文档级"内容：模块边界（C1/C2 处理）、trigger_log 表、Provider 适配器分层——均属 PRD 已要求解耦与可替换的实现手段，非新功能。

---

（文档结束）

