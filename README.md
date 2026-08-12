# omni-media-agent

> 自动化内容运营矩阵平台 —— 用 AI Agent 全自动运营多个垂类自媒体账号

一个面向「内容矩阵」场景的自动化运营平台：Agent 每天自动搜索垂直领域的信息与图片素材，生成符合平台风格的推文，并自动发布到小红书、抖音等渠道。平台同时提供多账号矩阵的统一管理能力。

## 典型场景

| 账号类型 | Agent 每日工作流示例 |
| --- | --- |
| 动物科普号 | 搜索"世界上奇特的动物"选题 → 检索资料与高清图片 → 生成科普推文 → 发布 |
| 地理科普号 | 搜索地理冷知识/地貌奇观 → 配图 → 生成推文 → 发布 |
| 更多垂类 | 历史、天文、美食、冷知识……可通过配置无限扩展 |

## 核心能力

### 1. 内容生产 Agent（Content Agent）
- **选题发现**：每日定时搜索领域热点与长尾选题，去重历史内容，避免重复发布
- **素材检索**：文本资料 + 图片素材双通道采集，来源可追溯；图片先检索外链，数量不足时用 GPT Image（默认 `gpt-image-2`）补齐，生成图片存入本地 MinIO
- **内容生成**：按平台风格模板（小红书种草体 / 抖音文案体）生成推文，含标题、正文、标签、配图说明
- **质量闸门**：LLM-as-Judge 对成稿打分（准确性、吸引力、平台合规），不合格自动重写

### 2. 账号矩阵管理（Account Hub）
- 多平台、多账号统一接入（小红书 / 抖音 / ……）
- 账号凭证与 Cookie 的加密存储与轮换
- 发布频率、时段、内容配比可按账号独立配置
- 发布结果回执与失败重试

### 3. 调度与编排（Scheduler & Orchestration）
- 基于 cron 的每日定时任务，按账号独立排程
- 选题 → 检索 → 生成 → 审核 → 发布 全链路状态机，可观测、可回放
- 人工介入点：支持"自动发布"与"人工审核后发布"两种模式

### 4. 数据看板（Analytics）
- 发布量、成功率、互动数据（点赞/收藏/评论）按账号聚合
- 选题效果回流，反哺选题策略

## 架构总览

```
┌─────────────────────────────────────────────────────────┐
│                     Dashboard / 管理台                    │
├─────────────────────────────────────────────────────────┤
│  Account Hub 账号矩阵管理  │  Analytics 数据看板          │
├─────────────────────────────────────────────────────────┤
│              Scheduler 调度器（cron / 状态机）            │
├─────────────────────────────────────────────────────────┤
│   Content Agent 内容生产流水线                            │
│   选题 → 检索(文本+图片) → 生成 → Judge审核 → 待发        │
├─────────────────────────────────────────────────────────┤
│   Publisher 发布适配层                                    │
│   小红书 adapter │ 抖音 adapter │ 更多平台 adapter        │
├─────────────────────────────────────────────────────────┤
│   存储层：PostgreSQL（账号/任务/内容） + 对象存储（素材）  │
└─────────────────────────────────────────────────────────┘
```

详细设计见 [docs/architecture.md](docs/architecture.md)。

## 本地 PostgreSQL 与小红书 MVP

先创建本地环境文件，并设置一个安全的 `OMNI_CREDENTIAL_KEY`。以下命令启动
开发数据库、应用迁移、安装浏览器运行时，并启动 API：

```bash
cp .env.example .env
docker compose up -d postgres minio
.venv/bin/alembic upgrade head
.venv/bin/playwright install chromium
.venv/bin/uvicorn apps.api.main:app --reload
```

从仓库根目录启动的 Python/Alembic 命令会自动读取被忽略的 `.env`（已导出的
环境变量优先）。API 启动后，在另一个终端执行 `cd apps/web && npm run dev`；默认
Vite `/api` 代理会转发到 `http://localhost:8000`。如需直接设置
`VITE_API_BASE=http://localhost:8000`，后端默认只允许本地 `:3000` 来源；可通过
逗号分隔的 `OMNI_CORS_ORIGINS` 显式收窄允许来源，不能使用通配符。

在实际使用小红书登录或发布前，请完整阅读
[XHS MVP 手工冒烟测试](docs/xhs-mvp-smoke-test.md)。它要求使用专用测试账号，
并说明会话失效、幂等发布和中断后的人工处理流程。

迁移集成测试只能使用独立的测试数据库，不能使用上面的开发数据库。首次运行时先
显式创建 `omni_media_test`，然后把测试 URL 指向它：

```bash
docker compose exec postgres createdb -U omni -O omni omni_media_test
POSTGRES_TEST_URL=postgresql+psycopg://omni:omni_local@localhost:5432/omni_media_test \
  .venv/bin/python -m pytest tests/integration/test_postgres_migrations.py -v
```

如果 `createdb` 报告数据库已存在，只能在确认它是本仓库专用的本地测试数据库后复用。
测试会拒绝数据库名不以 `_test` 结尾的 URL，在其中创建一次性的随机 schema，且不会
重置或删除 `public` schema 或数据库。

## 配图：检索 + 生图 + 对象存储

配图节点先按选题检索图片外链（Tavily `include_images`，只收公网 https），数量不足目标值时用
OpenAI GPT Image 补齐。生图接口只返回 base64，因此字节流必须先写入对象存储（compose 里的
MinIO）才能带着 URL 进流水线并被审核页展示。

```bash
docker compose up -d minio    # 控制台 http://localhost:9001
```

相关环境变量（完整列表见 `.env.example`）：

| 变量 | 说明 |
| --- | --- |
| `OMNI_IMAGE_API_KEY` | GPT Image 的 Key。留空则只用检索到的图片，不生图 |
| `OMNI_IMAGE_MODEL` | 默认 `gpt-image-2` |
| `OMNI_IMAGE_SIZE` | 默认 `1024x1536`（竖版，贴合小红书） |
| `OMNI_IMAGE_TARGET_COUNT` | 每篇稿件目标配图数，默认 4，上限 9 |
| `OMNI_MINIO_ENDPOINT` 等 | 对象存储连接信息；留空则禁用存储并跳过生图 |

注意两点：生图用的是独立的 `OMNI_IMAGE_API_KEY`，不复用 `OMNI_LLM_API_KEY`（文本模型的供应商
通常不提供 GPT Image）；桶按匿名可读创建，让素材地址在历史工单里长期有效，因此不要把任何非公开
内容写进这个桶。

## 代码结构

```
├── core/               # Agent 核心：模型、流水线图、节点、工具适配
│   ├── models/         # Pydantic DTO + SQLAlchemy 表（9 态工单状态机）
│   ├── storage/        # 图片对象存储（MinIO / S3 兼容）
│   └── agents/         # LangGraph 流水线（选题→去重→检索→配图→撰稿→评审→发布）
├── apps/
│   ├── api/            # FastAPI 管理台后端（账号/工单/审核 API）
│   ├── worker/         # APScheduler 调度进程（cron 按账号触发流水线）
│   └── web/            # React 管理台前端（见下节）
├── configs/            # accounts.yaml 字段示例（运行时账号存于数据库，由管理台增删）
├── tests/              # pytest（20 项：schemas / 去重 / 状态机 / API / 调度）
└── docs/               # 架构与决策文档
```

## 管理台前端（apps/web）

「Mission Control 深空控制台」暗色主题 React 管理台，对接 `apps/api` 的 FastAPI 后端；API 不可达时自动降级内置 Mock 数据，可独立预览。

- **技术栈**：Node 20 · React 19 + TypeScript · Vite 7 · Tailwind CSS 3.4 · shadcn/ui · framer-motion · @tanstack/react-query（10s 轮询）· react-router v7
- **四个页面**：
  - `/dashboard` — KPI 概览、9 态状态机流水线可视化、7 日发布趋势、账号健康卡（配额环 + cron 倒计时）、告警事件流
  - `/accounts` — 账号矩阵：24h cron 调度泳道时间线、配置卡网格（关键词/风格/配额）、详情抽屉（可改推文语言）、手动触发
  - `/jobs` — 内容工单：状态 chips 多选过滤 + 表格/看板双视图（卡片跨列 FLIP 动画）+ 560px 详情抽屉
  - `/review` — 人工审核工作台：FIFO 队列（等待时长 / ←→ 键盘切换）+ 小红书/抖音皮肤化草稿预览 + AI 评分/素材版权面板 + A/R 快捷键审批（409 冲突感知）
- **本地运行**：`cd apps/web && npm install && npm run dev`（详见 [apps/web/README.md](apps/web/README.md)；`src/components/ui/` 为 shadcn 原版组件，按该 README 一键再生）
- **对接后端**：`VITE_API_BASE=http://localhost:8000 npm run dev`，或同源反代 `/api`

## 合规说明

本项目仅用于学习与技术研究。自动化发布需遵守各平台的服务条款与社区规范，建议控制发布频率、保证内容原创性与信息准确性，避免触发平台风控。

## Roadmap

- [x] 内容生产 Agent MVP（单账号、单平台跑通"选题→发布"闭环，Mock 模式端到端可跑）
- [x] LLM-as-Judge 质量闸门（三维打分 + 自动修订，上限 2 次）
- [x] 调度器与状态机持久化（APScheduler cron + LangGraph 状态机落库）
- [x] 管理台前端（Dashboard / Accounts / Jobs / Review 四页）
- [ ] 小红书 / 抖音发布适配层（当前为 Mock adapter）
- [ ] 账号矩阵管理 + 加密凭证存储
- [ ] 数据看板与选题效果回流
