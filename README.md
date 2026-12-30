# ExpenseGuard

[![CI](https://github.com/nparanoia/ExpenseGuard/actions/workflows/ci.yml/badge.svg)](https://github.com/nparanoia/ExpenseGuard/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-0f6b47.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=111)
![AgentScope](https://img.shields.io/badge/AgentScope-2.0-6D28D9)

企业零信任报销风控与智能稽核双端系统：将**个人隐私账本**与**企业审核工作台**物理分库隔离，串联多格式票据零信任解析、同步规则分流、异步 Multi-Agent 交叉取证、财务经营问答与 T+1 离线批量审计。

本地单机或 Docker Compose 即可启动；默认配置与演示账号仅用于本机演示。

## 演示视频

> 完整交互录屏待补充（录制后上传至 GitHub 附件，将生成的 `https://github.com/user-attachments/assets/...` 链接单独一行粘贴到此处，即可直接渲染为可点击播放的原生 HTML5 视频，不占用仓库体积）。

演示流程：**个人隐私账本上传票据并受控上报** → **企业端 SSE 实时调查与工具调用轨迹** → **经理 / 财务审批与职责分离** → **财务看板 AI 经营分析与 T+1 离线批量审计** → **Hybrid RAG 制度问答**。

<!-- 录制完成后，将下方占位注释替换为单独一行的 GitHub 原生视频 URL：
https://github.com/user-attachments/assets/YOUR_VIDEO_ID
-->

## 系统架构

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/architecture-light.svg" />
    <img src="assets/architecture-light.svg" alt="ExpenseGuard 系统架构图" width="100%" />
  </picture>
</p>

## 核心设计

### 1. 双端物理隔离与零信任凭证引擎

- **双库隔离与受控上报**：个人账本与企业审核分库分服务部署，私密条目仅留本地；通过签名绑定码连接企业（内置私网 SSRF 校验），上报仅推送勾选条目的只写副本（`Idempotency-Key` 幂等防重）并只读回同步审核状态。
- **魔数定级与防篡改校验**：服务端忽略前端声明的文件扩展名与可信等级，按文件魔数解析并重算 `sha256` 定级——**L1** 国税数电 `.xml` 与国标 `.ofd`（三级兼容解析 + XXE / 压缩炸弹防护），**L2** 电子 / 扫描 `.pdf` 与图片（`pypdf` → `PyMuPDF` → 离线 `RapidOCR`，预留 VLM 兜底并比对申报金额），**L3** 无票手填说明（按自然年追踪单次与累计限额）。

### 2. 风控规则、并发一致性与职责分离

- **同步三层规则分流**：Layer 1 硬拦截（发票代码/号码唯一约束防重报、职级标准与限额、红字作废）结合 Layer 2/3 风险标注（同商户拆单、连续贴线、退票费、跨城时空冲突）；低风险单走快通道直达人工审批，灰区与大额单入队异步调查。
- **并发与查询保障**：审批流转使用原子条件 `UPDATE` + `version` 乐观锁防双击重审；多条件检索与汇总采用复合索引 SQL 下推、写时失效 `Cache-Aside`、`Singleflight` 防击穿与空值哨兵防穿透；核心入口配 Redis Lua 滑动窗口限流与熔断降级。
- **可靠队列与多库兼容**：外部 Worker 通过 `FOR UPDATE SKIP LOCKED` 无重复抢单并配租约超时回收；兼容 SQLite / PostgreSQL 16 / MySQL 8.0（Alembic 迁移）及本地 / S3 / RustFS / MinIO 对象存储。
- **五角色 RBAC 与职责分离（SoD）**：隔离普通员工、团队负责人、财务、内控审计与系统管理员视图；禁止自审、禁止财务账号代填个人报销、禁止系统管理员查看业务凭证附件与明细日志。

### 3. 受控 Multi-Agent 稽核与双端工作台

- **预水合取证与安全合并**：推理前按风险标签预水合考勤、差旅、日历、CRM、历史报销与制度片段；使用 `UNTRUSTED_CLAIM_DATA` 隔离用户输入防注入；代码级守门确保确定性规则风险**只升不降**，跨城消歧必须引用真实差旅或日历 ID。
- **选择性双 Agent Critic 质检**：对高风险、大额放行草案及跨城消歧执行红线检查与独立模型复核，缺漏工具可退回补充修订或保守升级人工。
- **混合检索、情景记忆与分布式 SSE**：制度问答采用 BM25 + 向量语义 + RRF 融合排序并附条款出处；人工审批推翻模型建议沉淀为情景记忆反哺同类调查；推理进度经 Redis Pub/Sub 支持跨容器实时 SSE 推送。
- **财务 Copilot 与 T+1 批量审计**：经营分析助手仅挂载受控只读聚合工具并支持多轮上下文压缩，引用单号经库内校验防幻觉；离线批量审计按部门与热点商户并发拉起子 Agent 排查线索，并按库内精确整数分重算涉案金额。
- **双端 React SPA**：个人端覆盖记账、本地识票预填、绑定管理与上报追踪；企业端覆盖五角色工作台、SSE 实时推理流、Recharts 费用看板、安全 Markdown 回答/表格渲染与多条件检索。

## 环境要求

- Python >= 3.11
- Node.js >= 20（仅修改前端源码构建时需要）
- Docker Desktop / Compose（仅多容器生产形态联调时需要）

## 快速启动

### 1. 本地零配置启动（SQLite + 内嵌 Worker）

```bash
pip install -r requirements.txt

# 终端 1：企业审核工作台（http://127.0.0.1:8002/）
python -m uvicorn backend.enterprise.app:app --host 127.0.0.1 --port 8002

# 终端 2：个人隐私账本（http://127.0.0.1:8010/）
python -m uvicorn backend.personal.app:app --host 127.0.0.1 --port 8010
```

> 首次从源码启动前端页面前，请先在 `frontend/enterprise` 与 `frontend/personal` 下执行 `npm install && npm run build`（使用下方 Docker Compose 启动会自动构建前端）。

### 2. 多容器生产形态启动（PostgreSQL + Redis + RustFS S3 + 独立 Worker）

```bash
cp .env.example .env   # 按需填入 DEEPSEEK_API_KEY 与密钥
docker compose -f docker-compose.prod.yml up -d --build

# 执行 Alembic 基线迁移（可选，兼容 SQLite / PostgreSQL / MySQL 8.0）
alembic upgrade head
```

## 内置演示账号

统一密码：`demo-pass-2026`（仅用于本地演示）

| 账号 | 角色与职责 |
|------|------------|
| `e012@example.com` | 普通员工：填报/重提报销单、上传票据自动回填、查看 SSE 推理轨迹与回复追问 |
| `e010@example.com` | 研发经理：一级审批、团队月度开销观测与 AI 经营分析 |
| `e003@example.com` | 财务负责人：财务终审队列（禁自审与代填）、付款导出、全公司看板与 AI 经营分析 |
| `auditor@example.com` | 内控审计：全量多条件检索、审计日志、T+1 多 Agent 批量审计 |
| `admin@example.com` | 系统管理员：动态费用标准、数据源降级开关、审批代理人、绑定码管理 |
| `personal@example.com` | 个人账本（`:8010`）：记账、本地识票预填、绑定企业授权码后勾选批量上报 |

## 项目结构

```text
backend/
├── enterprise/              # 企业风控审核服务 (:8002)
│   ├── adapters/            # 可降级数据源适配器（考勤 / 差旅 / 日历 / CRM / 发票查验）
│   ├── agents/              # 调查 Agent、Critic 质检、合并守门、财务 Copilot、T+1 审计、SSE 总线
│   ├── risk/                # 同步三层规则引擎（L1–L3 / 证据链生成）
│   ├── app.py               # FastAPI 路由与 RBAC / SoD 鉴权
│   ├── service.py           # 单据流转、原子审批锁、检索与统计聚合
│   └── worker.py            # 独立异步 Worker 进程（SKIP LOCKED + 租约回收）
├── personal/                # 个人隐私账本服务 (:8010)
└── shared/                  # 公共引擎（XML/OFD/PDF/OCR 解析、缓存、Lua 限流、熔断器、S3 存储）

frontend/
├── enterprise/              # 企业端 React + TypeScript + Recharts SPA
└── personal/                # 个人账本端 React + TypeScript SPA

migrations/                  # Alembic 多库基线迁移脚本
docker/                      # 多库初始化脚本与编排配置
tests/                       # 单元、并发锁、分布式 SSE 与接口回归测试
```

## 技术栈

| 类别 | 技术 |
|------|------|
| 前端 | React 18、TypeScript、Vite、Recharts、Lucide |
| 后端框架 | Python 3.11+、FastAPI、Uvicorn、Pydantic |
| 数据与迁移 | SQLAlchemy 2、Alembic、SQLite / PostgreSQL 16 / MySQL 8.0 |
| 缓存与协调 | Redis 7（Cache-Aside / Singleflight / Lua 滑动窗口限流 / Pub/Sub SSE） |
| 凭证解析 | `defusedxml`、OFD/SVG 矢量渲染、`pypdf`、`PyMuPDF`、`RapidOCR` |
| AI / Agent | AgentScope 2.0、DeepSeek Flash（OpenAI 兼容）、BM25 + Dense + RRF Hybrid RAG |
| 存储与部署 | `boto3`（S3 / RustFS / MinIO）、Docker Compose、Prometheus `/metrics` |
| 质量保障 | `pytest`、`ruff`、`mypy` |

## 配置与文档

| 文档 | 说明 |
|------|------|
| [`.env.example`](.env.example) | 本地与生产可插拔环境变量模板 |
| [`docker-compose.prod.yml`](docker-compose.prod.yml) | PostgreSQL + Redis + RustFS(S3) + 双副本 API / Worker 编排拓扑 |
| [`.github/workflows/ci.yml`](.github/workflows/ci.yml) | 前后端构建、静态检查与自动化测试流水线 |

## License

[MIT](LICENSE)
