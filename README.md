# ExpenseGuard

企业零信任报销风控与智能稽核双端系统，基于 FastAPI、React 与 AgentScope 构建，将个人隐私账本与企业审核工作台物理隔离，覆盖多格式票据零信任解析、同步规则分流、异步 Multi-Agent 交叉取证、财务经营问答与 T+1 离线批量审计。

本地单机或 Docker Compose 即可联调；默认配置与演示账号仅用于本机演示。

## 演示视频

<video src="media/acceptance-demo.mp4" controls width="100%"></video>

> 若当前阅读器未内嵌播放器，请直接点击：[观看完整系统架构与双端功能演示视频（`media/acceptance-demo.mp4`）](media/acceptance-demo.mp4)

> 数据来源说明：离线票据识别与风控评测基于公开数据集（SCID）及个人脱敏业务样本，原始数据集文件不随仓库分发。

## 系统架构

```mermaid
flowchart LR
  PWeb["personal SPA (:8010)"] --> PAPI["Personal API\n(独立账本库 / SSRF 防护)"]
  PAPI -- "绑定码 + Idempotency-Key" --> EAPI["Enterprise API (:8002)\n(RBAC / SoD / 规则引擎 L1–L3 / 缓存与限流)"]
  EWeb["enterprise SPA (:8002)"] --> EAPI

  EAPI -- "L1 低风险快通道" --> Appr["经理审批 → 财务终审 → 归档\n(原子条件 UPDATE + version 乐观锁)"]
  EAPI -- "灰区单据入队 RiskJob" --> Worker["独立 / 内嵌 Worker 池\n(SKIP LOCKED + 租约回收)"]

  Worker --> Agent["AgentScope + DeepSeek Flash\n(预水合取证 / 选择性双 Agent Critic / 安全合并)"]
  Agent <--> MemRag["Hybrid RAG 制度库 + Episodic Memory"]
  Agent -- "Redis Pub/Sub SSE" --> EAPI

  EAPI & PAPI & Worker -. "环境变量零改动切换" .-> Infra["PostgreSQL 16 / MySQL 8.0 (Alembic)\nRedis 7 · S3 / RustFS / MinIO"]
```

## 核心工程设计

### 1. 双端物理隔离与零信任凭证引擎（`backend/personal` & `backend/shared/extractors`）

- **双库隔离与受控上报**：个人账本与企业审核分库分服务部署，个人私密条目仅留本地库；绑定企业通过签名绑定码激活并配私网 SSRF 校验，上报仅推送用户勾选条目的标准化只写副本（`Idempotency-Key` 幂等防重）并回同步只读审核状态。
- **零信任文件定级与多格式解析**：服务端忽略前端声明的文件扩展名与可信等级，按文件魔数解析并重算 `sha256` 定级：
  - **L1（高可信）**：国税数电 `.xml`、国标 `.ofd`（内嵌 XML → 版式文字 → `PathObject` 矢量转 SVG + 离线 RapidOCR 三级兼容，内置 XXE 与反压缩炸弹防护）。
  - **L2（中可信）**：电子/扫描 `.pdf`、图片票据（`pypdf` → `PyMuPDF` → 离线 `RapidOCR`，预留可选 VLM 视觉模型兜底），自动比对申报金额（偏差打标 `ocr_mismatch` 强制禁用快通道）、提取起止行程、识别红字负数票与退票/改签手续费。
  - **L3（低可信）**：无原件手填票号或无票特批说明（按自然年追踪个人无票单次与年度累计限额）。

### 2. 风控规则、并发一致性与职责分离（`backend/enterprise` & `backend/shared`）

- **同步三层规则分流**：Layer 1 硬规则拦截（发票代码/号码唯一约束防重报、职级标准与按日/按次限额、红字作废、缺凭证拒绝）配合 Layer 2/3 风险标注（同商户拆单、连续贴线、退票费、跨城时空冲突、虚构客户招待）；常规低风险单进入快通道直达人工审批队列，灰区与大额单入队异步核查。
- **并发控制与存储优化**：审批节点通过数据库原子条件 `UPDATE`（校验前后状态与 `version` 乐观锁）防止并发双击重复审批；多条件检索与月度汇总采用复合索引 SQL 下推 + 写时失效 `Cache-Aside` + `Singleflight` 防击穿 + 空值哨兵防穿透；网关配 Redis Lua 原子滑动窗口限流与熔断降级保护。
- **异步队列与多库兼容**：外部 Worker 通过 `FOR UPDATE SKIP LOCKED` 无重复抢单并配租约超时回收防丢单；多副本启动建表通过 PostgreSQL `pg_advisory_lock` / MySQL `GET_LOCK` 互斥；兼容 SQLite / PostgreSQL 16 / MySQL 8.0 并提供 Alembic 基线迁移，凭证附件按环境变量切换本地目录或 S3/RustFS/MinIO（自动按需建桶）。
- **五角色 RBAC 与职责分离（SoD）**：隔离普通员工、团队负责人、财务、内控审计与系统管理员权限视图；禁止自审、禁止财务账号直接填报个人报销、禁止系统管理员查看业务凭证附件与明细日志。

### 3. 受控 Multi-Agent 稽核与双端工作台（`backend/enterprise/agents` & `frontend`）

- **上下文预水合与代码级安全合并**：首轮推理前按单据风险标签预水合考勤、差旅、日历、CRM、历史报销与制度片段并按品类裁剪制度与冗余工具 Schema；通过 `UNTRUSTED_CLAIM_DATA` 隔离表单与员工回复防 Prompt 注入；模型输出经代码守门——确定性规则风险**只升不降**，跨城消歧必须引用上下文真实存在的差旅或日历 ID。
- **选择性双 Agent Critic 质检**：针对高风险、大额（`>= 2000`）放行草案及跨城消歧执行确定性红线检查与独立模型复核，缺漏工具可退回补充修订（注入前序工具结果避免重复探查）或保守升级人工。
- **知识检索、情景记忆与分布式 SSE**：制度问答采用 BM25 + 向量语义 + RRF 混合检索并附原文条款出处；人工审批推翻模型建议（`human_override`）沉淀为情景记忆反哺后续同类调查；推理进度经 Redis Pub/Sub + 历史回放支持跨容器实时 SSE 推送。
- **财务多轮 Copilot 与 T+1 离线批量审计**：财务/团队经营助手基于受控只读 SQL 聚合工具与多轮上下文自动压缩回答经营问题，引用单号经库内校验防幻觉；T+1 批量审计按部门与热点商户并发拉起子 Agent 排查聚类线索，并基于库内精确整数分重算涉案金额。
- **双端 React SPA**：个人端覆盖记账、本地识票预填、企业绑定管理与上报追踪；企业端覆盖五角色工作台、SSE 实时推理流、Recharts 费用看板、多条件检索、审计线索跳转与制度问答。

## 环境要求

- Python >= 3.11
- Node.js >= 20（仅修改前端源码构建时需要）
- Docker Desktop / Compose（仅多容器生产形态联调时需要）

## 启动

### 1. 本地零配置启动（SQLite + 内嵌 Worker）

```bash
pip install -r requirements.txt

# 终端 1：启动企业审核工作台（http://127.0.0.1:8002/）
python -m uvicorn backend.enterprise.app:app --host 127.0.0.1 --port 8002

# 终端 2：启动个人隐私账本（http://127.0.0.1:8010/）
python -m uvicorn backend.personal.app:app --host 127.0.0.1 --port 8010
```

> 首次本地源码启动前端页面前，请先在 `frontend/enterprise` 与 `frontend/personal` 下执行 `npm install && npm run build`（使用下方 Docker Compose 启动则会自动构建前端）。

### 2. 多容器生产形态启动（PostgreSQL + Redis + RustFS S3 + 独立 Worker）

```bash
cp .env.example .env   # 按需填入 DEEPSEEK_API_KEY 与生产密钥
docker compose -f docker-compose.prod.yml up -d --build

# 执行 Alembic 数据库基线迁移（可选，兼容 SQLite / PostgreSQL / MySQL 8.0）
alembic upgrade head
```

### 3. 内置演示账号（统一密码：`demo-pass-2026`）

| 账号 | 角色与职责 |
|---|---|
| `e012@example.com` | 普通员工：填报/重提报销单、上传多格式凭证自动回填、查看 SSE 推理轨迹与回复追问 |
| `e010@example.com` | 研发经理：一级审批、团队月度开销观测与 AI 经营分析 |
| `e003@example.com` | 财务负责人：财务终审队列（禁止自审与代填）、付款导出、全公司看板与 AI 经营分析 |
| `auditor@example.com` | 内控审计：全量多条件检索、审计日志、T+1 多 Agent 批量审计 |
| `admin@example.com` | 系统管理员：动态费用标准、数据源降级开关、审批代理人、个人端绑定码管理 |
| `personal@example.com` | 个人账本（`:8010`）：记账、本地识票预填、绑定企业授权码后勾选批量上报 |

## 项目结构

```text
backend/
├── enterprise/              # 企业风控审核服务 (:8002)
│   ├── adapters/            # 可降级数据源适配器（考勤 / 差旅 / 日历 / CRM / 发票查验）
│   ├── agents/              # 调查 Agent、Critic 质检、合并守门、财务 Copilot、T+1 审计、SSE 总线
│   ├── risk/                # 同步三层规则引擎（L1–L3 / 证据链生成）
│   ├── app.py               # FastAPI 路由与 RBAC / SoD 鉴权
│   ├── service.py           # 核心单据流转、原子审批锁、检索与统计聚合
│   └── worker.py            # 独立异步 Worker 进程（SKIP LOCKED + 租约回收）
├── personal/                # 个人隐私账本服务 (:8010)
└── shared/                  # 公共引擎（XML/OFD/PDF/OCR 解析、缓存、Lua 限流、熔断器、S3 存储、DDL 兼容）

frontend/
├── enterprise/              # 企业端 React + TypeScript + Recharts SPA
└── personal/                # 个人账本端 React + TypeScript SPA

migrations/                  # Alembic 多库基线迁移脚本
docker/                      # 多库初始化脚本与容器编排支持
tests/                       # 全链路单元、并发锁、分布式 SSE 与防呆回归测试
evals/                       # 规则门禁、公开 OCR 基准与对比评测脚本
```

## 技术栈

| 类别 | 技术 |
|------|------|
| 前端 | React 18、TypeScript、Vite、Recharts、Lucide |
| 后端框架 | Python 3.11+、FastAPI、Uvicorn、Pydantic |
| 数据与迁移 | SQLAlchemy 2、Alembic、SQLite / PostgreSQL 16 / MySQL 8.0 |
| 缓存与分布式协调 | Redis 7（Cache-Aside / Singleflight / Lua 滑动窗口限流 / Pub/Sub SSE） |
| 凭证解析 | `defusedxml`、OFD/SVG 矢量渲染、`pypdf`、`PyMuPDF`、`RapidOCR` |
| AI / Agent | AgentScope 2.0、DeepSeek Flash（OpenAI 兼容接口）、BM25 + Dense + RRF Hybrid RAG |
| 存储与部署 | `boto3`（S3 / RustFS / MinIO）、Docker Compose、Prometheus `/metrics` |
| 质量保障 | `pytest`、`ruff`、`mypy` |

## 配置与文档

| 文档 | 说明 |
|------|------|
| [`.env.example`](.env.example) | 本地与生产可插拔环境变量模板 |
| [`docker-compose.prod.yml`](docker-compose.prod.yml) | PostgreSQL + Redis + RustFS(S3) + 双副本 API/Worker 编排拓扑 |
| [`media/acceptance-demo.mp4`](media/acceptance-demo.mp4) | 双端工作流与 Multi-Agent 交互演示视频 |
