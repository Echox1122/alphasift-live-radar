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
- 盘中动量信号：按本轮涨速、当日涨幅、日内位置、量比、成交额与形态确认打 0–100 动量分，命中者展示在动量榜，其中前 `momentum_candidate_n` 只额外进入技术面候选池（不因不在异动榜前列而丢掉技术面/综合分）
- 实时可视化界面：深色/浅色主题切换（记忆偏好）、市场宽度涨跌分布柱状图、盘中动量信号榜（日内位置条）、异动榜/动量榜分时迷你图、运行概览（市场宽度/评分留痕/动量命中/技术面覆盖）、点击"指标"直接跳转个股技术分析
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
| `scan_archive_enabled` | true | 交易时段把每轮扫描的异动分/技术分/综合分留痕到 `scan_archive`（每日每只保留最后一轮） |
| `scan_archive_keep_days` | 400 | 评分留痕保留天数 |
| `momentum_enabled` | true | 是否启用盘中动量信号监测 |
| `momentum_min_score` | 55.0 | 动量命中阈值（0–100；同时要求本轮上涨、当日上涨） |
| `momentum_top_n` | 30 | 动量信号榜最多展示多少只 |
| `momentum_candidate_n` | 15 | 动量榜前 N 只额外进入技术面候选池 |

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
| `scan_archive_enabled` | true | 交易时段是否记录真实盘中评分留痕 |
| `scan_archive_keep_days` | 400 | 留痕保留天数（每日每只一行，约 5000 行/天） |

### 真实盘中评分留痕（`scan_archive`）

回测检验里的 `composite` 异动侧是日线代理，和线上真实 `alert_score` 不同源。为了以后能用真实分数复检，服务在**交易时段**每轮扫描后把全市场每只股票的 `alert`（真实异动分）、`technical`（候选池技术面分，未覆盖为空 + `tech_as_of` 记录用的是哪天的日线）、`composite`、`level` 按 `(交易日, 代码)` UPSERT 进 `scan_archive`：每个交易日只保留当日最后一轮（接近收盘）的快照，盘后静默扫描不会覆盖；留痕失败只写 `state["archive"]["error"]`，不影响扫描主流程。观察值在 `/api/state` 的 `archive` 字段（`date/rows/updated_at/error`）。

攒够交易日之后，直接用真实盘中分做同样的分层检验（`updated_at` 早于 `--archive-min-time` 的留痕会被剔除，默认 14:30:00）：

```bash
python tools/score_eval.py --source archive --horizons 1,3,5 --min-codes 10
# 也可以分段：--split year / --split half / --split regime
```

前向收益有两种价格来源（输出 `price_src` 列和"前向收益价格来源"一行标注）：本地日线已回填到该日且之后 h 日齐全的股票用前复权日线（`kline`）；其余（绝大多数股票没有回填日线）自动退回用留痕里每天记录的 `price` 序列近似（`archive`，未复权、按留痕交易日计数）——这样全市场 5500+ 只留痕票都能直接检验，不必先把 5000 多只的 3 年日线全部回填（要更精确再分批回填日线，回填到的票会自动切到 `kline`）。

留痕连续性检查（漏记交易日 / 盘中停更 / 收盘前停跑 / 行数异常）：

```bash
python tools/archive_check.py                 # 默认检查到最近一个已收盘交易日
python tools/archive_check.py --min-rows 4000 --strict --json data/logs/archive_check.json
```

输出每日"行数 / 技术面覆盖 / 最后更新时间 / 状态"与漏记交易日清单；交易时段内默认把今天标为"进行中"（超过 5 分钟未更新会追加"盘中停更"），`--strict` 时有漏记或异常返回非 0，适合每天收盘后跑一次。

## 盘中动量信号（进入技术面候选池）与实时可视化

动量监测（`app/momentum.py`）在每轮扫描后执行，只用到当前快照与本轮变化，不含未来数据，也不预测后续走势：

- 口径（0–100 分）：本轮涨速 `poll_change_pct`（+1.5% 封顶 25 分） + 当日涨幅 `change_pct`（+6% 封顶 20 分） + 日内位置 `pos=(price-low)/(high-low)`（0~20 分，一字板按 0.5 计 10 分） + 量比 `volume_ratio`（5 倍封顶 20 分） + 成交额 `amount_wan`（3000 万封顶 5 分） + 形态确认（本轮上涨 & 当日上涨 & 贴近日内高点 ≥0.8，加 10 分）；分档 强 ≥70 / 中 ≥55 / 弱；
- 命中条件：`score >= momentum_min_score` 且本轮上涨、当日上涨；命中按动量分降序取前 `momentum_top_n` 只写入 `state["momentum"]`；
- 进入候选池：前 `momentum_candidate_n` 只的代码作为 `extra_codes` 传给 `market_tech.annotate`，与"异动分前 `scan_tech_top_n` 只 + 自选股"一起打技术面分、综合分并参与统一重排；`state["momentum_meta"]` 给出 `hits / shown / candidates / extra_in_pool / min_score / error`；
- 降级：动量模块异常时只记录 `momentum_meta.error`，扫描与留痕照常进行；关掉 `momentum_enabled` 时回到原逻辑。

界面（`app/index.html`，参考 [ZhuLinsen/alphasift](https://github.com/ZhuLinsen/alphasift) 的深色工作台风格重做，零前端依赖）：

- 顶部 sticky 状态栏：市场状态、服务状态（脉冲点）、AI 配置、红涨绿跌、深色/浅色主题切换（`localStorage` 记忆 `radar-theme`，默认深色）；
- KPI 行：股票池、本次行情（含部分批次失败提示）、上涨占比、平均涨跌、动量命中、扫描耗时、最近扫描、当前异动；
- 市场宽度：6 档涨跌分布柱状图（≥7% / 3~7% / 0~3% / -3~0% / -7%~-3% / ≤-7%）+ 上涨/下跌/平盘/样本数，数据来自 `state["breadth"]`；
- 运行概览：评分留痕 `state["archive"]`、动量监测 `momentum_meta`、技术面覆盖 `tech_coverage`（含"含动量信号扩容 N 只"）；
- 盘中动量信号榜：现价、当日/本轮涨跌、日内位置条、量比、动量分、技术面、综合分、依据、分时迷你图（`state["spark"]`，最近 30 轮价格）与"指标"快捷跳转；
- 全市场异动榜：新增分时迷你图列，同时命中动量的标的带"动量"标签；
- 扫描设置新增动量阈值 / 动量榜数量 / 动量入池数量，保存即时生效。

> 动量分与榜单只是盘中状态描述，不构成买卖建议，不提供买卖点、目标价或收益承诺。

## 研究工具：批量回填 + 评分分层检验

评分体系（异动 0.6 / 技术面 0.4、五维分档阈值）目前都是规则设定的，这两个脚本用来检验"它到底有没有区分度"。

```bash
# 1) 回填历史日线（断点续传 + 限速 + 进度；默认 baostock，约 1.5 秒/只）
python tools/backfill.py --universe 100 --days 420 --interval 0.2

# 2) 用本地日线做分层检验，输出终端表格 + data/eval/score_eval_<时间>.json
python tools/score_eval.py --min-bars 60 --horizons 1,3,5 --min-codes 10

# 3) 扩样本后按年分段复检（固定标的池：只留首根日线早于 2024-01-01 的股票，保证各年横截面一致）
python tools/score_eval.py --min-bars 60 --horizons 1,3,5 --min-codes 10 --split year --panel-start 2024-01-01

# 4) 按市场状态分段（等权市场指数在 60 日均线上方=上行，下方=下行；均线成形前的暖机期不纳入）
python tools/score_eval.py --min-bars 60 --horizons 1,3,5 --min-codes 10 --split regime --regime-window 60 --panel-start 2024-01-01
```

`tools/backfill.py`：`--universe N` 从本地股票池等距抽样（自动剔除 ST/退市，确定性可复现）；`--codes` / `--codes-file` 指定代码；本地"足够新（`--fresh-days`）+ 根数够（`--min-bars`）+ **已覆盖到 `--days` 那么久**"三者都满足才跳过，否则整段重拉（`full` 模式 UPSERT，能把历史从 1 年补到 3 年）；单只失败不影响整批，结束打印成功/跳过/失败/新增行数。代码前缀按市场映射（`6/9` 沪、`0/3` 深、`4/8/92` 北交所）；baostock 不提供北交所数据，`920xxx` 会明确失败跳过，可改用别的数据源补。

`tools/score_eval.py` 支持 `--split none|year|half|regime`（按自然年/半年/市场状态分段，各段独立出分档表与 IC；`regime` 用面板内等权收益累乘出市场指数，相对 `--regime-window` 日均线判上行/下行）、`--panel-start YYYY-MM-DD`（固定标的池，避免某年只有新股或只有老股），分段模式下 `result` 为空、各段结果写在 JSON 的 `periods` 里，并在末尾打印一张**分段汇总对照表**（各区间综合分/技术面分 IC、强-弱分档差、单调性，同时写入 JSON 的 `summary`），用来横向看"负 IC 是否稳定、是否只在特定阶段出现"。

`tools/score_eval.py` 做两类统计：

- **分档表**：把 `tech`（技术面分）、`composite`（综合分）、`proxy_alert`（日线代理异动分）按 强/偏强/中性/偏弱/弱 分组，看未来 1/3/5 日的收益均值、中位数、胜率，并给出单调性判定（递减 / 递增 / 非单调）；
- **横截面 Rank IC**：逐日算分数与未来收益的 Spearman 秩相关，对天数取均值，给 IC 标准差、t 值、IC>0 天数占比；除三个合成分外，还会单独给出 `d_ma / d_macd / d_rsi / d_boll / d_volume` 五个维度的 IC，用于判断哪一维真正有信息。

口径与局限（脚本每次运行都会打印，写在这里避免误读）：

- 技术面分严格只用当日及以前的日线（`rolling/ewm` 因果），前向收益取该股自身第 t+h 个交易日收盘，停牌缺行不填补；`tests/test_score_history.py` 有"末行 = 实时评分"对拍测试防止两套口径漂移；
- 真实盘中异动分无法回溯，`composite / proxy_alert` 的异动侧是**日线代理**（`min(|涨跌幅|/8%,1)×40 + min(量比/8,1)×40 + min(成交额万/5000,1)×20`），与线上 `alert_score` 不同源，只能用它判断"异动维度有没有增量信息"；
- 未计交易成本、涨跌停无法成交、流动性冲击，未做样本外切分与多重检验校正，**不能当作策略回测结论**；
- 只输出统计描述，不构成任何买卖建议。

检验结论（第二轮·扩样本：371 只 × 3 年，2023-11 ~ 2026-12，278,250 行）：**负 IC 跨年度、跨市场状态稳定存在，且持有期越长越明显**——综合分 IC 从 1 日 -0.050 递减到 20 日 -0.083（5 日 -0.065）、技术面分 5 日 -0.042；2023/2024/2025/2026 四个年度段全部为负（2025 最弱，技术面 5 日仅 -0.025）；按等权市场指数 60 日均线切分，负 IC 主要集中在下行段（技术面 5 日 -0.089，强档 5 日均值 -1.75% vs 中性 +1.17%），上行段技术面几乎为 0；分档均值仍非单调、极差小（5 日 ±0.5% 量级），未计成本，**不能据此反向调参或下注**，建议定位为"状态描述与风险提示"。首轮（101 只 × 14 个月）结论同向（综合分 5 日 -0.061）。完整表格、解读与局限见 [`docs/score_check_report.md`](docs/score_check_report.md)。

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

覆盖市场状态与法定节假日识别（2025–2027，经官方通知核验）、代码规范化、异动评分与冷却去重、行情行解析、批次失败上报、数据库清理、前端提示渲染、历史K线清洗与缓存降级（`kline`）、Baostock 会话复用与批量预取（`kline`）、技术指标数值与边界（`indicators`）、图表序列与指标同口径（`chart_series`）、综合评分分档与缺维折算（`scoring`）、扫描内候选池技术面叠加与覆盖统计（`market_tech`）、`/api/indicators` 路由结构/降级/缓存与失效、历史评分序列与实时评分对拍（`score_history`）、前向收益/分档/IC 统计（`score_check`）、盘中评分留痕的 UPSERT/清理/扫描写库与失败隔离（`scan_archive`）、盘中动量信号评分与候选池扩容（`momentum`、`market_tech` 的 `extra_codes`、`scan_once` 的 `breadth/momentum/momentum_meta/spark` 与动量异常降级）、前端主题/宽度/动量榜/迷你图静态检查（`test_ui`）、回填与检验脚本（`tools/backfill`、`tools/score_eval`，含 `--source archive`）。测试用临时数据库隔离与 mock 数据源，不触碰真实数据、不打网络。

## 交易日历

`market_status()` 会识别周末与法定节假日，休市日不执行全市场扫描，避免污染历史快照与异动记录。内置 2025–2027 年节假日安排，均已按国务院办公厅通知原文核验（2025：国办发明电〔2024〕12号；2026：2025-11-04 通知；2027：2026-11-05 通知），只收录工作日法定假日。年份更新或临时调整可在 `config.json` 中维护，无需改代码：

| 参数 | 含义 |
|---|---|
| `holidays` | 追加休市日，格式 `YYYY-MM-DD` 数组 |
| `extra_trading_days` | 调休开市日，优先级高于 `holidays` |

当部分行情批次拉取失败时，页面"本次行情"卡片会显示失败组数提示，接口 `state.partial_failures` 同步给出计数，便于识别行情不完整。

## 本次研究范围

- 覆盖：A股全市场、盘中分钟级快照、结构化异动识别、盘中动量信号监测与候选池扩容、深色/浅色实时可视化页面、AI解释接口、单只股票日线技术指标与综合评分（可选增强）、扫描候选池技术面叠加与综合分重排、历史日线回填与评分分层检验（研究工具）
- 未覆盖：逐笔行情、完整回测框架（交易成本/滑点/涨跌停与停牌成交约束）、样本外切分与多重检验校正、组合权重、实盘执行；`tools/score_eval.py` 只做统计描述（分档均值/胜率/Rank IC），不是策略回测
- 数据局限：免费公开接口存在延迟、限频、字段口径变化风险（如 akshare 接口更名已做兼容）
- 复检建议：若要把它升级为“量化策略”，必须补齐标的池、频率、资金规模、回测区间与成本、杠杆/做空约束，并进行样本外检验、参数敏感性、多重检验校正和容量评估

## 合规声明

本项目仅用于技术研究和个人观察，不构成投资建议，不提供买卖点、目标价或收益承诺。任何投资决策应结合个人风险承受能力独立判断，必要时咨询持牌专业机构。市场有风险，投资需谨慎。过往表现不预示未来收益。
