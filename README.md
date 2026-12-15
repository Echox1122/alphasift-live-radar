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

## 数据说明

- 股票池：EastMoney datacenter 公开接口，低频拉取
- 实时行情：腾讯公开批量行情接口，免费、准实时
- 免费行情可能有数秒到数十秒延迟，也可能因访问频率过高被临时限制
- 项目没有接入交易所 Level-1/Level-2 授权行情，不能宣称真正逐笔实时

## 运行测试

项目内置回归测试（纯标准库，无需额外依赖）：

```bash
python -m unittest discover -s tests -v
```

覆盖市场状态与法定节假日识别（2025–2027，经官方通知核验）、代码规范化、异动评分与冷却去重、行情行解析、批次失败上报、数据库清理、前端提示渲染。测试用临时数据库隔离，不触碰真实数据。

## 交易日历

`market_status()` 会识别周末与法定节假日，休市日不执行全市场扫描，避免污染历史快照与异动记录。内置 2025–2027 年节假日安排，均已按国务院办公厅通知原文核验（2025：国办发明电〔2024〕12号；2026：2025-11-04 通知；2027：2026-11-05 通知），只收录工作日法定假日。年份更新或临时调整可在 `config.json` 中维护，无需改代码：

| 参数 | 含义 |
|---|---|
| `holidays` | 追加休市日，格式 `YYYY-MM-DD` 数组 |
| `extra_trading_days` | 调休开市日，优先级高于 `holidays` |

当部分行情批次拉取失败时，页面"本次行情"卡片会显示失败组数提示，接口 `state.partial_failures` 同步给出计数，便于识别行情不完整。

## 本次研究范围

- 覆盖：A股全市场、盘中分钟级快照、结构化异动识别、页面展示、AI解释接口
- 未覆盖：逐笔行情、回测、因子有效性检验、交易成本建模、组合权重、实盘执行
- 数据局限：免费公开接口存在延迟、限频、字段口径变化风险
- 复检建议：若要把它升级为“量化策略”，必须补齐标的池、频率、资金规模、回测区间与成本、杠杆/做空约束，并进行样本外检验、参数敏感性、多重检验校正和容量评估

## 合规声明

本项目仅用于技术研究和个人观察，不构成投资建议，不提供买卖点、目标价或收益承诺。任何投资决策应结合个人风险承受能力独立判断，必要时咨询持牌专业机构。市场有风险，投资需谨慎。过往表现不预示未来收益。
