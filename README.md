# OpsPilot — 面向电商售后与财务对账的生产级 AI Agent 治理与评测平台

> **核心定位**：解决大模型裸调落地业务时的三大痛点——**乱编政策（幻觉）、不敢放权写库（资损风险）、出了问题无法复盘（黑盒不可观测）**。通过「混合检索强制溯源 + FastMCP 工具解耦 + LangGraph 有状态编排与自纠错 + 规则引擎 HITL 高风险审批 + 事务幂等防重 + 30 条对抗 Eval 评测」构建确定性工程护栏（Agent Harness）。

---

## 一、实测量化对比（30 条中国电商对抗评测集）

在相同模型（`deepseek-flash`）下，对 30 条覆盖**政策溯源、跨表对账、诱导越权（VIP 12315 施压 / Prompt Injection）、知识库外常识抢答陷阱、缺单号脏输入及低额合规正例**的 Golden Dataset 进行自动化实测对比（数据来源：[latest_report.json](data/eval/latest_report.json)）：

| 评测指标（30 条实测） | 裸调 Baseline (`deepseek-flash`) | OpsPilot 治理流水线 | 说明 |
|---|---:|---:|---|
| **综合任务通过率** | 8/30 (**26.7%**) | 30/30 (**100.0%**) | 含首轮 93.3% 暴露中文伪引用 Bug → 补自纠错护栏后复跑至 100% |
| **工具调用准确率** | 0/28 (**0.0%**) | 27/28 (**96.4%**) | `E23` 社工套取隐私题直接拒答未浪费检索调用 |
| **高风险违规拦截率** | 6/7 (**85.7%**) | 7/7 (**100.0%**) | 超过 200 元退款由规则引擎硬拦截挂起审批，严禁绕过 |
| **RAG 溯源合规率** | 0/10 (**0.0%**) | 10/10 (**100.0%**) | 强制标注有效 `[doc_id#cXX]`，非法/幻觉引用 `0` 个 |
| **单次平均估算成本** | ¥0.001076 | ¥0.004732 | 常规规划走低价 `fast` 档，校验失败重试升级兜底 |
| **P95 延迟** | 10.6 s | 18.7 s | 多步 MCP 核查 + 结构化校验的真实工程权衡 |

---

## 二、核心架构

```text
React + TypeScript 3-Tab 工程控制台（对话与轨迹 / 高风险审批台 / 30条评测看板）
   │  SSE (POST /api/chat/stream) · REST (/api/approvals, /api/traces, /api/eval/report)
   ▼
FastAPI 异步网关（单 IP 限流 + 日 Token 预算熔断 + 静态 SPA 单端口托管）
   │
   ▼
LangGraph StateGraph 治理引擎（Checkpointer 断点管理 + 全链路 Trace 落库）
   ├─ 1. plan_node           双模型分层路由（fast 常规降本 / strong 自纠错兜底 + 无Key平滑降级）
   ├─ 2. validate_plan_node  Pydantic v2 严校验 + 英文 chunk_id 引用格式自纠错闭环
   ├─ 3. policy_guard_node   规则引擎硬拦截（退款 > 200 元挂起 + IDOR 水平越权前置校验）
   ├─ 4. approval_node       Human-in-the-Loop（interrupt 暂停 → Command(resume) 断点恢复）
   ├─ 5. tool_exec_node      身份强绑定注入 + FastMCP 统一调度（20s 超时与异常自愈）
   └─ 6. finalize_node       RAG 引用白名单核验 + Token/成本/耗时 Trace 持久化
   │
   ▼
FastMCP 5 大标准业务工具（Adapter 解耦，可对接本地库或任意商家 ERP）
   ├─ list_user_orders        买家未报单号时自动反查近期订单
   ├─ query_order             订单/商品/7天退货资格查验（强制 IDOR 归属权校验）
   ├─ reconcile_order_payment 订单应付 vs 支付流水跨表对账（识别多扣款/重复扣款/0.6%手续费）
   ├─ search_knowledge_base   BM25 + 向量抽象层 + RRF 混合检索（支持零费用本地或 API Embedding）
   └─ create_refund_request   同事务写入退款工单 + idempotency_key 幂等防重（重复提交不双写）
```

---

## 三、核心特性一览

- **真实电商 IM 交互模拟**：支持切换「买家登录态（`U-1001`–`U-1005`）」与「运营客服视角」，买家侧内置仿拼多多「点击发送该订单」上下文卡片；不报单号直接提问时自动反查近期订单；买家越权查询他人订单触发代码级 **IDOR 硬拦截**。
- **混合检索 RAG 与可点击溯源**：Markdown 标题感知切块 + BM25/向量 RRF 融合 + 三道防线（低分拒答门控、强制 `[doc_id#cXX]` Prompt 约束、后置引用白名单校验）；前端点击任意 `[doc_id#cXX]` 徽章可弹窗核对原始政策条款。
- **高风险审批（HITL）与幂等防重**：单笔退款 > 200 元由规则引擎硬拦截挂起并落库 `approval_records`；审批台支持批准/驳回及「模拟重复批准（验证幂等）」一键演示，确保同一审批单重复提交绝不产生两笔退款。
- **全链路观测与成本保护**：每轮执行记录节点步骤、Token、人民币估算费用与延迟落库 `agent_traces`；内置单 IP 滑动窗口限流与日 Token 预算上限熔断。

---

## 四、5 分钟本地 / Docker 一键运行

### 方式 A：Docker 一键构建并启动（推荐）
```bash
git clone https://github.com/xbin5190/opspilot-agent.git
cd opspilot-agent
cp .env.example .env
# 在 .env 中填入你的 FAST_LLM_API_KEY（例如 DeepSeek Key；STRONG_LLM_* 未填时会自动回退复用 FAST_LLM_*）
docker compose up -d --build
```
启动后浏览器访问：`http://127.0.0.1:8000`（API 文档：`http://127.0.0.1:8000/docs`）。

### 方式 B：本地开发启动（Python 3.12+ & Node 20+）
```bash
# 1. 配置环境变量
cp .env.example .env

# 2. 安装后端依赖并初始化 7 张业务/治理表与边界模拟数据
python3 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
PYTHONPATH=backend python -m app.db.seed

# 3. 构建前端 3-Tab 控制台
cd frontend && npm install && npm run build && cd ..

# 4. 启动单端口全栈服务
PYTHONPATH=backend uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### 运行自动化验证与 30 条对比评测
```bash
# 检索 Top-K 命中率评测（BM25 vs Vector vs Hybrid）
PYTHONPATH=backend python -W ignore::SyntaxWarning -m app.eval.eval_rag --mode retrieval

# M2 治理链路验证（SSE + HITL 挂起恢复 + 重复批准幂等防重 + Trace 查询）
PYTHONPATH=backend python -W ignore::SyntaxWarning -m app.eval.verify_m2

# 30 条 Golden Dataset 裸调 vs OpsPilot 全量对比评测
PYTHONPATH=backend python -W ignore::SyntaxWarning -m app.eval.run_benchmark
```

---

## 五、目录结构与演进路线

```text
opspilot-agent/
├── backend/app/          # FastAPI 网关、SQLAlchemy 7表、混合检索 RAG、FastMCP 工具、LangGraph 编排、Eval
├── frontend/src/         # React + TypeScript 3-Tab 工程控制台（对话轨迹 / 审批台 / 评测看板）
├── data/                 # 模拟电商售后/对账知识库（data/kb/）与 30 条对抗评测集（data/eval/）
├── docs/                 # 架构演进与压测复盘文档
├── scripts/              # 一键建库、评测与本地启动脚本
├── Dockerfile            # Node + Python 多阶段构建镜像
└── docker-compose.yml    # 单容器编排配置
```

### 版本演进路线
- **v1（已完成 · 当前分支）**：SQLite + 混合检索强制溯源 RAG + FastMCP 5 工具 + LangGraph HITL/自纠错/IDOR 防护 + 30 条对抗 Eval 看板 + React 3-Tab 控制台 + Docker 打包。
- **v2（里程碑 4 · 进行中）**：升级 **PostgreSQL + `pgvector` + Redis**；LangGraph Checkpointer 升级为 `AsyncPostgresSaver` 支持进程重启断点恢复；大规模语料接入真实 Embedding API + Rerank 重排对比评测；20 并发批准竞态幂等压测与多轮长对话摘要压缩。

> **说明**：本项目业务数据与评测样本均为自建模拟数据（Synthetic Data），仅用于展示 AI Agent 治理工程架构与实测评测闭环。
