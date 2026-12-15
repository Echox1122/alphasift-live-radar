# AlphaSift Live Radar

A股全市场盘中异动雷达：免费公开行情、分钟级扫描、SQLite 留痕、页面展示与可选 AI 风险复核。

> 这是一个**监控与研究辅助工具**，不连接券商或交易账户，不自动下单，不提供买卖建议，也不承诺收益。

## 它能做什么

- 拉取 A 股全市场股票池，约 30 分钟刷新一次
- 盘中每 60 秒批量扫描全市场行情
- 识别当日涨跌异动、轮询价格异动、成交量突增
- 按价格变化、成交量、流动性构造综合异动评分
- 异动写入 SQLite，支持后续复盘
- Web 页面展示全市场异动榜、自选股和提醒
- 可选查单只股票的日线技术指标（MA/EMA/MACD/RSI/KDJ/BOLL/量比），需安装 pandas 与 akshare/baostock
- 综合评分：盘中异动分（0.6）+ 技术面五维分（0.4）合成 0–100 的强弱描述，附分项依据
- 扫描结果按综合分重排：候选池（异动分前 N 只 + 自选股）自动叠加日线技术面分，缺缓存则按异动分排序并明示覆盖率
- 可选接入 OpenAI 兼容模型，对异动做结构化解释和风险复核
- 未配置 AI Key 时自动使用本地规则解释

## 它不是

- 不是逐笔行情系统
- 不是高频交易系统
- 不是自动交易程序
- 不是收益保证或荐股工具
- 不是已经通过完整回验的量化策略

## 架构

```text
EastMoney datacenter  ──> 股票池 / 行业 / PE / PB（低频）
                              │
                              v
Tencent batch quote API ──> 全市场行情批量轮询（500 只/批）
                              │
                              v
SignalEngine ──> 涨跌 / 轮询变化 / 成交量突增 / 异动评分
                              │
                              ├──> SQLite 快照与异动留痕
                              ├──> Web UI / JSON API
                              └──> 可选 AI 结构化解释

（可选增强，延迟加载）
AKShare / Baostock ──> kline.py（日线入 SQLite daily_kline）
                          └──> indicators.py（指标 + 图表序列）──> scoring.py（综合分）
```

## 快速开始

需要 Python 3.10+，项目本身零第三方依赖。

```bash
git clone https://github.com/<你的账号>/alphasift-live-radar.git
cd alphasift-live-radar
python run.py
```

打开：

```text
http://127.0.0.1:8767/
```

Windows 用户也可以双击项目目录下的 `启动LiveRadar.bat`。

## 配置

首次运行后会生成 `config.json`。你也可以先复制示例：

```bash
cp config.example.json config.json
```

主要参数：

| 参数 | 默认值 | 含义 |
|---|---:|---|
| `scan_interval_seconds` | 60 | 全市场扫描间隔 |
| `universe_refresh_minutes` | 30 | 股票池刷新间隔 |
| `quote_batch_size` | 500 | 腾讯行情每批代码数；实测 1000 会触发 414 |
| `max_workers` | 2 | 并发批次数 |
| `alert_daily_change_pct` | 3.0 | 当日涨跌提醒阈值 |
| `alert_poll_change_pct` | 0.8 | 相邻两次扫描变化阈值 |
| `alert_volume_multiplier` | 3.0 | 成交量放大倍数 |
| `alert_cooldown_minutes` | 15 | 同类异动冷却时间 |
| `watchlist` | 5 只示例股 | 自选股监控列表 |
| `indicator_cache_seconds` | 60 | `/api/indicators` 内存缓存秒数，0 表示不缓存 |
| `kline_prefetch_on_start` | false | 启动时是否预取自选股日线 |
| `kline_prefetch_limit` | 30 | 单次预取最多几只（上限 50） |
| `kline_prefetch_source` | auto | 预取数据源：`auto` / `akshare` / `baostock` |
| `scan_tech_enabled` | true | 扫描时给候选池叠加技术面分与综合分 |
| `scan_tech_top_n` | 60 | 候选池大小（异动分前 N 只 + 自选股） |
| `kline_autofill_enabled` | false | 后台渐进补候选池日线（默认关闭） |
| `kline_autofill_batch` | 3 | 每轮补几只 |
| `kline_autofill_interval_seconds` | 30 | 每轮间隔（最小 5 秒） |

## 可选 AI 复核

复制环境变量模板：

```bash
cp .env.example .env
```

以 DeepSeek 为例：

```env
OPENAI_API_KEY=sk-...
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
```

AI 只接收页面给出的结构化行情字段，不读取新闻或公告原文；提示词明确禁止编造事实、财务数据或收益预测。调用失败时自动降级为本地规则解释。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 当前状态、异动榜、自选股和提醒 |
| GET | `/api/config` | 当前配置 |
| POST | `/api/config` | 更新配置 |
| POST | `/api/refresh` | 立即扫描 |
| POST | `/api/alerts/clear` | 清空页面提醒 |
| GET | `/api/search?q=代码或名称` | 搜索股票池 |
| GET | `/api/ai/explain?code=600519` | 生成异动解释与风险复核 |
| GET | `/api/indicators?code=600519` | 个股日线技术指标 + 综合评分 + 图表序列（可选 `offline=1` 只读缓存、`refresh=1` 强制更新） |
| POST | `/api/kline/prefetch` | 批量预取日线（`{"codes":[...],"limit":30}`，不传 codes 默认自选股） |

## 技术指标（可选增强）

页面"个股技术分析"面板输入 6 位代码即可查看日线技术指标，接口 `GET /api/indicators?code=` 同步提供。

- 数据：前复权日线，走 AKShare（自动兼容新名 `stock_zh_a_hist_em` / 旧名 `stock_zh_a_hist`）或 Baostock，写入 `data/radar.db` 的 `daily_kline` 表，按交易日增量更新
- 指标：MA5/10/20、EMA12/26、MACD、RSI6/12/24、KDJ、BOLL(20,2)、量比；每个指标标注最少所需 K 线根数与计算口径，数据不足时返回 `null` 不硬算；只用截至最新一根 K 线的数据，无未来函数
- 依赖：`pandas` 与技术指标功能强相关，`akshare`/`baostock` 为延迟导入的可选数据源——**未安装时主程序照常运行**，指标查询自动降级到本地缓存并提示
- 免费数据源可能被临时限流（东财 push2 接口约 5 分钟恢复），命中时自动降级到缓存，不阻塞主流程
- 图表：`/api/indicators` 同时返回 `chart`（尾部 90 根的收盘 / MA20 / BOLL 上下轨序列），页面用**纯 SVG**画迷你走势图，无任何前端依赖；图上最后一点与指标表数值同口径（实测 MA20 与 BOLL 完全对齐）
- 性能：指标接口内存缓存 `indicator_cache_seconds`（默认 60 秒，`refresh=1` 强制穿透，同代码并发请求只算一次，失败不缓存）；Baostock 复用登录会话（首次含登录约 5.5 秒，之后每只约 1.5 秒）；支持批量预取 `POST /api/kline/prefetch` 或页面"预取自选股K线"按钮，也可用 `kline_prefetch_on_start` 启动时自动预热自选股
- 只输出客观技术数值，不给买卖点、目标价或收益承诺

## 综合评分（技术面维度）

`/api/indicators` 返回中的 `scoring` 字段把"盘中异动分"与"日线技术面分"合成一个 0–100 的**强弱描述**（强 / 偏强 / 中性 / 偏弱 / 弱），只做数值刻画与分项拆解，不构成投资建议。

- 技术面 5 个维度各 20 分：均线排列（收盘价与 MA5/10/20 的相对位置）、MACD 动能（DIF/DEA/零轴关系与柱状符号）、RSI(12) 位置（按区间分档）、BOLL 位置（%B 所在区间）、量能（量比区间，仅描述活跃度不含方向）
- 缺维折算：某个维度数据不足时不给分，按其余可用维度等权折算到 100 分制，并在 `missing` 中列出缺失维度
- 综合分 = `0.6 × 异动分 + 0.4 × 技术面分`；缺任一侧时只保留另一侧并在 `note` 中说明（`weights_used` 给出实际权重）
- 权重、分档阈值、RSI/BOLL/量比区间规则都集中在 `app/scoring.py` 顶部常量，便于复现与调整口径
- 每个分项都给出 `score / max / label / detail`（如"收盘 1525.00，MA5 1531.06…；4 项多头条件满足 1 项"），可解释、可核对

## 技术面进入全市场扫描（候选池叠加 + 综合分重排）

扫描结果 `state.top_signals` 的每条记录除 `score`（异动分）外，新增 `technical`、`composite`、`composite_level`；页面异动榜对应新增"技术面""综合分"两列，卡片标题下显示本轮覆盖率。

为什么是"候选池"而不是 5200 只全算：
- A 股约 5200 只，每只都要 200+ 根日线，Baostock 单只约 1.5 秒 → 全量冷启动要一小时以上，塞进 60 秒的扫描周期不现实，也会把免费数据源打到限流；
- 所以扫描内只对**候选池**（异动分前 `scan_tech_top_n` 只 + 自选股）打分，且**只读本地 `daily_kline` 缓存、零网络等待**；未覆盖的股票 `technical=null`，`composite` 退回异动分参与同一榜单；
- 技术面只用"最近一个已完成交易日"的日线（不掺当日未收盘 K 线），盘中不漂移，因此按 `(code, 最后K线日期)` 记忆化，同一交易日同一只只算一次；
- 想提高覆盖率：`POST /api/kline/prefetch`、页面"预取自选股K线"，或开启 `kline_autofill_enabled` 让后台每轮补 `kline_autofill_batch` 只（同一只每进程只尝试一次，不反复打无效请求）。

口径提醒：综合分 = `0.6 × 异动 + 0.4 × 技术面`，所以技术面弱的高异动股会被重排到后面（例如异动 80 分 + 技术面 30 分 = 60 分，低于未覆盖但异动 78 分的票）。这是预期行为，`tech_coverage.note` 与页面覆盖率一行都会明示"未覆盖按异动分排序"。

| 配置项 | 默认 | 含义 |
|---|---:|---|
| `scan_tech_enabled` | true | 是否在扫描中叠加技术面（关掉则完全走原异动分逻辑） |
| `scan_tech_top_n` | 60 | 候选池大小（异动分前 N 只，另加自选股） |
| `kline_autofill_enabled` | false | 后台渐进补候选池日线 |
| `kline_autofill_batch` | 3 | 每轮补几只 |
| `kline_autofill_interval_seconds` | 30 | 每轮间隔（最小 5 秒） |

## 安装依赖

核心功能（全市场扫描、异动评分、页面、SQLite）**零第三方依赖**，Python 3.10+ 标准库即可运行。可选增强（日线K线 + 技术指标 + 综合评分）按需安装：

```bash
pip install -r requirements.txt   # pandas + akshare + baostock
```

## 数据说明

- 股票池：EastMoney datacenter 公开接口，低频拉取
- 实时行情：腾讯公开批量行情接口，免费、准实时
- 免费行情可能有数秒到数十秒延迟，也可能因访问频率过高被临时限制
- 项目没有接入交易所 Level-1/Level-2 授权行情，不能宣称真正逐笔实时

## 运行测试

项目内置回归测试（核心用例为纯标准库；技术指标相关用例需 `pandas`，CI 已自动安装）：

```bash
python -m unittest discover -s tests -v
```

仓库自带 GitHub Actions（`.github/workflows/tests.yml`），每次 push 在 Python 3.10 / 3.12 下自动跑全量测试。

覆盖市场状态与法定节假日识别（2025–2027，经官方通知核验）、代码规范化、异动评分与冷却去重、行情行解析、批次失败上报、数据库清理、前端提示渲染、历史K线清洗与缓存降级（`kline`）、Baostock 会话复用与批量预取（`kline`）、技术指标数值与边界（`indicators`）、图表序列与指标同口径（`chart_series`）、综合评分分档与缺维折算（`scoring`）、扫描内候选池技术面叠加与覆盖统计（`market_tech`）、`/api/indicators` 路由结构/降级/缓存与失效。测试用临时数据库隔离与 mock 数据源，不触碰真实数据、不打网络。

## 交易日历

`market_status()` 会识别周末与法定节假日，休市日不执行全市场扫描，避免污染历史快照与异动记录。内置 2025–2027 年节假日安排，均已按国务院办公厅通知原文核验（2025：国办发明电〔2024〕12号；2026：2025-11-04 通知；2027：2026-11-05 通知），只收录工作日法定假日。年份更新或临时调整可在 `config.json` 中维护，无需改代码：

| 参数 | 含义 |
|---|---|
| `holidays` | 追加休市日，格式 `YYYY-MM-DD` 数组 |
| `extra_trading_days` | 调休开市日，优先级高于 `holidays` |

当部分行情批次拉取失败时，页面"本次行情"卡片会显示失败组数提示，接口 `state.partial_failures` 同步给出计数，便于识别行情不完整。

## 本次研究范围

- 覆盖：A股全市场、盘中分钟级快照、结构化异动识别、页面展示、AI解释接口、单只股票日线技术指标与综合评分（可选增强）、扫描候选池技术面叠加与综合分重排
- 未覆盖：逐笔行情、完整回测框架、因子有效性检验、交易成本建模、组合权重、实盘执行
- 数据局限：免费公开接口存在延迟、限频、字段口径变化风险（如 akshare 接口更名已做兼容）
- 复检建议：若要把它升级为“量化策略”，必须补齐标的池、频率、资金规模、回测区间与成本、杠杆/做空约束，并进行样本外检验、参数敏感性、多重检验校正和容量评估

## 合规声明

本项目仅用于技术研究和个人观察，不构成投资建议，不提供买卖点、目标价或收益承诺。任何投资决策应结合个人风险承受能力独立判断，必要时咨询持牌专业机构。市场有风险，投资需谨慎。过往表现不预示未来收益。
