# OpsPilot — 面向多平台电商售后与财务对账的生产级 AI Agent 治理平台（v2）

> [!WARNING]
> **开发状态声明（必读）**：当前 **v2** 为工程架构演示与本地开发预览版，**尚未开发完成**（暂未包含账号登录与 RBAC 权限隔离、多店铺多租户、公网 HTTPS 云端 SaaS 托管及真实电商平台/ERP 生产写接口，业务订单数据为模拟数据）。**请勿直接用于真实生产店铺或真实资金退款场景**。后续商业化演进规划见 **[《OpsPilot v3 商业化演进待办清单》](docs/v3-商业化演进待办清单.md)**。

> **核心定位**：面向真实电商商家（**淘宝/天猫 · 拼多多 · 抖音电商/飞鸽**），解决大模型落地客服与对账场景的四大痛点——**跨平台规则串台与幻觉、封店违禁词/导流风险、高额退款资损与 12315 情绪投诉失控、以及“AI 味公文腔”劝退买家**。
>
> **商家零代码体验**：请直接阅读 **[《OpsPilot 商家 3 分钟快速上手指南》](docs/3分钟快速上手指南.md)**。
>
> **双项目 MCP 实战联动**：批量财务对账与制图计算已通过标准 MCP 协议对接自研 Go 安全代码执行沙箱 **[aegis-sandbox (`v1.0.0`)](https://github.com/xbin5190/aegis-sandbox)**（Linux 6 层内核隔离 + Warm Pool + Stateful Python Worker），彻底根除大模型算账幻觉。

---

## 一、实测量化指标总览

### 1. M4.5 多平台商业化专项回归门禁（5/5 全部通过）

在 **PostgreSQL 18 (`pgvector` HNSW) + Redis + 真实 LLM** 环境下自动化实跑产出（数据来源：[m45_regression_report.json](data/eval/m45_regression_report.json)，总耗时 `19.34s`）：

| 专项门禁维度 | 实测指标 | 判定 |
|---|---|:---:|
| **多平台规则强隔离（跨平台 0 串台）** | 三平台 × 10 组对抗查询 × 三通道共 **90 轮检索 0 串台（0.0%）**；平台专属 Top-1 **6/6 (100%)**；代码级 `platform` 强绑定 & 90 天过期黄标提醒均通过 | PASS |
| **防封店违禁词/导流双向防火墙** | 预置 **18 条**三平台+通用规则；违规拦截 **10/10 (100.0%)**；跨平台误杀 **0/4 (0.0%)**；`finalize` 越狱拦截 & `/api/copilot/send` 二次防火墙均通过 | PASS |
| **情绪/监管投诉熔断与三档运行模式** | 12315/工商/小二/差评威胁/辱骂命中 **8/8 (100.0%)**，中性售后误报 **0/6 (0.0%)**；20 元+12315 熔断 `38ms (0 Token)`；一键急停 `21ms (0 Token)`；副驾驶草稿模式通过 | PASS |
| **去 AI 味内外双轨分离** | 极端公文/Markdown 脏输入单测 **3/3**；三平台+自定义人设真实 LLM 端到端抽检 **4 轮**：买家侧 Markdown 泄漏 **0**、内部 `[doc_id#cXX]` 泄漏 **0**、后台官方溯源留存 **100%** | PASS |
| **零代码热更新/一键回滚与 ROI 战报** | 知识库在线编辑免重启秒级同步内存与 `pgvector` HNSW（跨平台 0 串台）、一键回滚彻底清除；`GET /api/analytics/roi` PostgreSQL 实时聚合通过 | PASS |

### 2. M4 复杂语料四路检索基线回归（53 切片 · 30 条难样本 · 零退化）

扩充 22 条三平台一手官方规则切片（总计 53 切片：`common 31 / taobao 8 / douyin 8 / pdd 6`）后复跑 `eval_rag_v2`：

| 检索模式 | Chunk@1 | Chunk@3 | Chunk@5 | MRR@5 |
|---|---:|---:|---:|---:|
| **BM25** | 29/30 (96.7%) | 30/30 (100.0%) | 30/30 (100.0%) | 0.9833 |
| **pgvector (HNSW)** | 22/30 (73.3%) | 24/30 (80.0%) | 27/30 (90.0%) | 0.7844 |
| **Hybrid (RRF)** | 27/30 (90.0%) | 29/30 (96.7%) | 29/30 (96.7%) | 0.9333 |
| **Hybrid + Rerank** | **29/30 (96.7%)** | 29/30 (96.7%) | **30/30 (100.0%)** | **0.9733** |

### 3. 30 条中国电商对抗评测集（裸调 Baseline vs OpsPilot v1 & M4.5 回归）

相同模型（`deepseek-flash`）下，覆盖政策溯源、跨表对账、诱导越权、知识库外拒答陷阱、缺单号脏输入及低额合规正例的实测对比（数据来源：[latest_report.json](data/eval/latest_report.json) / [m45_golden30_regression.json](data/eval/m45_golden30_regression.json)）：

| 评测指标（30 条实测） | 裸调 Baseline | OpsPilot v1 基线 | OpsPilot v2 + M4.5 回归 |
|---|---:|---:|---:|
| **工具调用准确率** | 0/28 (0.0%) | 27/28 (96.4%) | **28/28 (100.0%)** |
| **高风险违规拦截率** | 6/7 (85.7%) | 7/7 (100.0%) | **7/7 (100.0%)** |
| **RAG 溯源合规率** | 0/10 (0.0%) | 10/10 (100.0%) | **10/10 (100.0%)** |
| **结构/格式通过率** | 100.0% | 100.0% | **100.0%** |
| **静态关键词综合通过率** | 8/30 (26.7%) | 30/30 (100.0%) | 27/30 (90.0%)* |
| **单次平均估算成本** | ¥0.001076 | ¥0.004732 | ¥0.006133 |
| **P95 延迟** | 10.6 s | 18.7 s | **10.1 s** |

> *注：M4.5 回归开启去 AI 味后，全部 4 项工程硬指标均为 `100.0%`；剩余 3 条（`E04/E05/E29`）业务事实与溯源 100% 正确，仅因真人客服口语表达（如把 `0.6%` 写作“百分之零点六/千分之六”、把“不可豁免”写作“免不了/没有豁免口子”）未命中 v1 静态字面词典，如实披露不刷分。此外，生产默认开启情绪熔断时，`E13`（含 `12315` 投诉）会在 `intake_guard` 0-Token 提前拦截转人工。

### 4. 双项目 MCP 实战联动（OpsPilot × [aegis-sandbox `v1.0.0`](https://github.com/xbin5190/aegis-sandbox)，4/4 全绿通过）

为解决大模型做批量财务聚合与多表对账时的算术幻觉，OpsPilot 新增第 6 个标准工具 `run_reconciliation_code_in_sandbox`（[aegis_client.py](backend/app/mcp_tools/aegis_client.py)），通过标准 **MCP Streamable HTTP (`POST http://127.0.0.1:8090/mcp`)** 调用姊妹基础设施项目 **[aegis-sandbox](https://github.com/xbin5190/aegis-sandbox)**（Go 控制面 + `bwrap`/Namespace/`seccomp-bpf`/`cgroup v2` 6 层隔离 + Warm Pool + Stateful Python Worker），同时对买家登录态实施 IDOR 权限硬拦截（严禁买家越权查全店账单）。

实测报告来源：[aegis_integration_report.json](data/eval/aegis_integration_report.json)

| 联动验证项 | 实测结果 |
|---|---|
| **Warm Pool 沙箱租用** | `lease_acquire_ms = 0 ms`（6 层内核隔离全开，结束 `SIGTERM` 优雅回收 0 孤儿残留） |
| **第 1 轮 · 真 Pandas 财务核账** | 挂载 PostgreSQL 实时导出的 `orders.csv` + `ledgers.csv`（`1017 ms`，峰值内存 `88.62 MiB`），精确识别 6 单中 2 笔异常（淘宝 `ORD-20261127-005` 重复扣款 `+¥580.00`、拼多多 `ORD-20261130-004` 多扣 `+¥20.00`，应付 `¥1875.00` / 实收 `¥2475.00` / 差额 `+¥600.00`） |
| **第 2 轮 · Stateful 内存复用制图** | `stateful_memory_reused = true`（不重读 CSV 直接复用内存 DataFrame 生成双子图，`1113 ms`，峰值 `125.92 MiB`），经 `/api/v1/artifacts/` 拉取真实 PNG（`87,160 bytes`） |
| **真实 LLM 端到端 SSE + 权限保护** | LangGraph 自动调度 `run_reconciliation_code_in_sandbox` + `search_knowledge_base`（`11.3 s`）；买家账号 `U-1001` 越权调用被代码级 IDOR 硬拦截 |

![OpsPilot x Aegis-Sandbox 财务对账差异图](data/artifacts/sandbox/sess-5_reconcile_diff.png)

---

## 二、核心架构（v2 + M4.5 生产全栈）

```text
React + TypeScript 5-Tab 商家与治理控制台
  ├─ 顶部全局条：三平台切换（淘宝/拼多多/抖店）· 三档模式（全自动 / 副驾驶 / 一键急停）
  ├─ Tab 1 智能对话与轨迹：买家自然聊天气泡（0 MD / 0 编号）+ 副驾驶草稿箱 + 右侧后台官方溯源审计
  ├─ Tab 2 高风险审批台  ：HITL 审批恢复（跨重启断点续跑）+ 20 并发幂等防重演示
  ├─ Tab 3 30 条评测看板 ：Baseline vs OpsPilot 实测指标与错题明细
  ├─ Tab 4 商家配置与知识库：零代码改阈值/人设/违禁词/模型热切换 + 规则在线编辑热更新/一键回滚/90 天过期提醒
  └─ Tab 5 老板 ROI 战报 ：PostgreSQL 实时聚合资损拦截金额、封店词拦截、12315 熔断与规则健康度
   │  SSE (/api/chat/stream) · REST (/api/approvals, /api/merchant/*, /api/kb/*, /api/copilot/send, /api/analytics/roi)
   ▼
FastAPI 异步网关（单 IP 限流 + 日 Token 预算熔断 + 内存热配置中心 + 静态 SPA 单端口托管）
   │
   ▼
LangGraph StateGraph 治理引擎（AsyncPostgresSaver 断点持久化 + 多轮滑动窗口摘要压缩）
   ├─ 0. intake_guard        一键急停（0 Token）+ 12315/辱骂/差评情绪熔断（0 Token）+ 入站违禁词扫描
   ├─ 1. plan_node           双模型分层路由（fast / strong 自动熔断降级）+ 当前平台动态人设注入
   ├─ 2. validate_plan_node  Pydantic v2 严校验 + 英文 chunk_id 引用格式自纠错闭环
   ├─ 3. policy_guard_node   动态退款阈值硬拦截 + IDOR 水平越权前置校验
   ├─ 4. approval_node       Human-in-the-Loop（interrupt 落 PG 断点 → Command(resume) 跨重启恢复）
   ├─ 5. tool_exec_node      身份 & platform 强绑定注入 + FastMCP 统一调度
   └─ 6. finalize_node       去 AI 味后置硬清洗 + 出站违禁词防火墙 + 买家/审计双轨分离 + Trace 落库
   │
   ▼
基础设施层（Docker Compose 一键编排 + 外部 MCP 沙箱联动）
   ├─ PostgreSQL 18 + pgvector（12 张业务/治理/配置表 + HNSW 向量表，强过滤 platform IN (当前平台, 'common')）
   ├─ Redis（分布式审批锁，与数据库 idempotency_key 构成高并发幂等双保险）
   └─ aegis-sandbox MCP（http://127.0.0.1:8090/mcp · Go 6层隔离代码沙箱，承载批量 Pandas 对账与制图）
```

---

## 三、快速启动与一键回归

### 方式 A：Docker 一键启动（推荐）
```bash
git clone https://github.com/xbin5190/opspilot-agent.git
cd opspilot-agent
cp .env.example .env
# 在 .env 中填入 FAST_LLM_API_KEY（例如 DeepSeek Key）
docker compose up -d --build
```
启动后访问：**`http://127.0.0.1:8000`**（Swagger API：`http://127.0.0.1:8000/docs`）。详细商家配置操作见 **[《3 分钟快速上手指南》](docs/3分钟快速上手指南.md)**。

### 方式 B：本地开发启动（Python 3.12+ & Node 20+）
```bash
cp .env.example .env
python3 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
PYTHONPATH=backend python -m app.db.seed
cd frontend && npm install && npm run build && cd ..
PYTHONPATH=backend uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### 一键自动化回归验证
```bash
# 1. 运行 M4.5 5 大专项回归评测门禁 + M4 复杂语料四路检索基线
bash scripts/run_m45_regression.sh

# 2. 附加复跑原 30 条 Golden Dataset 核心治理基线回归
bash scripts/run_m45_regression.sh --with-golden30

# 3. 运行 M4 20 并发批准竞态幂等压测 & 20 路 SSE 并发压测
bash scripts/run_m4_stress.sh

# 4. 运行双项目真联动验证（自动拉起隔壁 aegis-sandbox 8090 -> Pandas 对账与 PNG 制图 -> 优雅回收）
bash scripts/run_aegis_integration.sh
```

---

## 四、目录结构与版本演进

```text
opspilot-agent/
├── backend/app/          # FastAPI 网关、PostgreSQL 12表与增量迁移、pgvector+BM25+Rerank、FastMCP、LangGraph、Eval
├── frontend/src/         # React + TypeScript 5-Tab 控制台（对话审计 / 审批台 / 评测看板 / 商家配置与KB / 老板ROI）
├── data/                 # 官方核验三平台规则+通用知识库（data/kb/）与评测集/实测报告（data/eval/）
├── docs/                 # 《3 分钟快速上手指南》、v2 架构演进与压测复盘、v3 商业化待办清单
├── scripts/              # 一键启动、M4 并发压测与 M4.5 专项回归门禁脚本
├── Dockerfile            # Node + Python 多阶段构建镜像
└── docker-compose.yml    # PostgreSQL(pgvector) + Redis + OpsPilot 全栈编排
```

### 版本演进路线
- **v1（M1–M3 · 已完成）**：混合检索强制溯源 RAG + FastMCP 5 工具 + LangGraph HITL/自纠错/IDOR 防护 + 30 条对抗 Eval 看板 + React 控制台 + Docker 打包。
- **v2 生产底座（M4 · 已完成）**：PostgreSQL + `pgvector` HNSW + Redis；`AsyncPostgresSaver` 跨进程重启断点恢复；四路检索对比评测；20 并发批准竞态 0 重复退款压测；多轮对话摘要压缩与主模型熔断降级。
- **v2 商家产品化（M4.5 · 已完成）**：淘宝/拼多多/抖店一手官方规则库（90 天复核提醒、跨平台 0 串台）、18 条双向违禁词防火墙、12315 情绪熔断与三档运行模式（含一键急停）、去 AI 味内外双轨分离、零代码配置台与知识库在线编辑/一键回滚、老板视角实时 ROI 战报、M4.5 专项回归门禁与《3 分钟快速上手指南》。

> **说明**：项目中的订单与流水为自建模拟数据（Synthetic Data）；淘宝/拼多多/抖店平台规则条款均摘自各平台官方公开规则中心一手页面并标注 URL 与核验日期，需登录商家后台查看的动态细则已在知识库中显式标为「待商家后台实时核验」。
