# OpsPilot — 面向多平台电商售后与财务对账的生产级 AI Agent 治理平台

> **项目定位**：构建面向真实电商场景（淘宝/天猫 · 拼多多 · 抖音电商）的确定性 AI Agent 治理底座（Agent Harness），解决大模型落地业务时的核心痛点——跨平台规则串台与幻觉、封店违禁词/导流风险、高额退款资损、黑盒不可观测与复杂财务算术幻觉。

---

## 一、核心工程模块设计

| 模块 | 核心技术栈 | 解决的业务与工程问题 |
|---|---|---|
| **1. 多平台数据与配置底座** | PostgreSQL 18 + `asyncpg` + SQLAlchemy（12 张核心表）+ 内存热配置中心 | 跨表订单/支付流水核对、多平台动态配置热更新、知识库版本快照与一键回滚 |
| **2. 多平台强隔离混合检索 RAG** | BM25 + `pgvector` HNSW + 多特征 Rerank + 强制引用 `[doc_id#cXX]` | 一手官方规则溯源与 90 天复核提醒，`platform IN (当前平台, 'common')` 0 串台硬隔离 |
| **3. Agent 治理编排（Harness）** | LangGraph (`StateGraph` + `AsyncPostgresSaver`) + FastMCP + Pydantic v2 | 情绪/12315 熔断、18 条双向违禁词防火墙、格式自纠错、高额退款 HITL 跨重启断点恢复、IDOR 越权拦截、去 AI 味双轨输出 |
| **4. 并发防重与流式网关** | FastAPI + SSE + Redis 分布式锁 + 数据库幂等键 | 流式实时展示思考/工具/溯源/审批事件，高并发批准严格 0 重复退款，单 IP 限流与日预算保护 |
| **5. 外部安全沙箱 MCP 联动** | 标准 MCP Streamable HTTP 对接 [`aegis-sandbox`](https://github.com/xbin5190/aegis-sandbox) | 将批量财务订单/流水 CSV 交由 Go 6 层内核隔离沙箱跑真 Python/Pandas/Matplotlib 对账与制图，消除算术幻觉 |
| **6. 自动化回归与控制台** | 30 条 Golden Dataset + M4.5 5 大专项回归门禁 + React/TS 5-Tab 控制台 | 全部指标可一键复跑验证，控制台支持零代码配置、知识库热更回滚与实时老板 ROI 战报 |

---

## 二、双模型分层路由与成本治理

所有模型调用统一通过抽象路由层（OpenAI 兼容接口）与轻量熔断器（Circuit Breaker）管理，支持零代码热切换：

1. **轻量/高频层（`fast` 档，如 `deepseek-flash`）**：承担日常意图规划、常规问答与大批量回归评测，压低单次调用成本；
2. **高阶/兜底层（`strong` 档）**：仅在结构化校验连续失败自纠错或主模型异常故障时自动路由兜底，主模型连续失败自动触发熔断降级，保障业务不中断；
3. **检索向量层**：支持本地零费用特征向量 + BM25 + 多特征 Rerank 精排，也可通过 `EMBEDDING_PROVIDER` 零代码切换云端语义 Embedding API。

---

## 三、目录结构与工程红线

```text
opspilot-agent/
├── PROJECT.md              # 项目总控手册（本文件）
├── ROADMAP.md              # 工程里程碑路线图与验收状态
├── README.md               # 项目主页与实测指标总览
├── .env.example            # 环境变量模板（真实密钥仅存本地 .env，严禁入库）
├── docs/                   # 商家快速上手指南、v2 架构演进与压测复盘、v3 演进待办
├── data/                   # 官方核验三平台规则库、评测集、实测报告与沙箱图表产物
├── backend/                # FastAPI + LangGraph + FastMCP + PostgreSQL/pgvector + Eval
├── frontend/               # React + TypeScript 5-Tab 工程与商家控制台
└── scripts/                # 一键建库、本地启动、并发压测、M4.5 回归与双项目联动脚本
```

### 工程红线
1. **绝不泄露密钥**：真实 API Key 仅存本地 `.env` 或脱敏热配置，严禁提交到版本库。
2. **数据与指标诚实透明**：订单/流水为自建模拟数据（Synthetic Data），平台规则仅采信一手官方规则中心并标注 URL 与核验日期，所有文档指标均来自真实可复跑脚本输出。
3. **先验证再交付**：任何改动必须经过真实运行与回归门禁核验后方可合并。
