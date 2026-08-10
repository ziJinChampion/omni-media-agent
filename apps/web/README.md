# Omni Media Agent 管理台（apps/web）

「Mission Control 深空控制台」暗色主题的 React 管理台，对接本仓库 `apps/api` 的 FastAPI 后端；API 不可达时自动降级内置 Mock 数据，可独立预览。

## 技术栈

Node.js 20 · React 19 + TypeScript · Vite 7.2.4 · Tailwind CSS 3.4.19 · shadcn/ui · framer-motion · @tanstack/react-query · react-router v7 · sonner · lucide-react

## 页面

| 路由 | 功能 |
| --- | --- |
| `/dashboard` | KPI 概览、状态机流水线、7 日发布趋势、账号健康、告警事件流 |
| `/accounts` | 账号矩阵：24h cron 调度泳道时间线、配置卡、详情抽屉、手动触发 |
| `/jobs` | 内容工单：9 态 chips 过滤 + 表格/看板双视图 + 工单详情抽屉 |
| `/review` | 审核工作台：FIFO 队列 + 小红书/抖音皮肤化草稿预览 + A/R 快捷键审批 |

## 本地运行

```bash
npm install
npm run dev        # http://localhost:3000
npm run build      # 产物 dist/
```

## 关于 src/components/ui/（重要）

该目录未随源码提交（50+ 个 shadcn/ui 原版组件，体积大且可机械再生）。clone 后执行：

```bash
npx shadcn@latest init   # 已有 components.json，直接确认即可
npx shadcn@latest add accordion alert-dialog alert aspect-ratio avatar badge breadcrumb button-group button calendar card carousel chart checkbox collapsible command context-menu dialog drawer dropdown-menu empty field form hover-card input-group input-otp input item kbd label menubar navigation-menu pagination popover progress radio-group resizable scroll-area select separator sheet sidebar skeleton slider sonner spinner switch table tabs textarea toggle-group toggle tooltip
```

`components.json`、`tailwind.config.js`、`src/index.css` 已包含全部 design token，再生后即可正常构建。

## 对接后端

- API 基地址：环境变量 `VITE_API_BASE`，默认 `/api`。开发服务器会将默认 `/api`
  代理到 `http://localhost:8000` 并去掉 `/api` 前缀，因此通常只需运行 `npm run dev`。
- 如需直接连接 FastAPI（默认 :8000），可运行
  `VITE_API_BASE=http://localhost:8000 npm run dev`。后端默认仅允许
  `http://localhost:3000` 和 `http://127.0.0.1:3000`；可用逗号分隔的
  `OMNI_CORS_ORIGINS` 配置其他明确来源，不能使用 `*`。
- 后端不可达时前端自动切换 Mock 模式（Topbar 显示 MOCK 徽章，Mock 数据由本地 tick 驱动状态机流转，便于演示）。

## 小红书 MVP 联调

在仓库根目录先启动后端依赖；不要把凭证填入前端环境变量：

```bash
cp .env.example .env
docker compose up -d postgres
.venv/bin/alembic upgrade head
.venv/bin/playwright install chromium
.venv/bin/uvicorn apps.api.main:app --reload
```

从仓库根目录运行的 host Python/Alembic 命令会自动读取 `.env`（已导出的环境变量
优先）。然后在本目录运行 `npm run dev`，默认 `/api` 代理会连接本地 API。实际登录和
测试发布只允许使用专用 XHS 测试账号，并按仓库根目录的
[`docs/xhs-mvp-smoke-test.md`](../../docs/xhs-mvp-smoke-test.md) 执行。

PostgreSQL 迁移集成测试不使用 `omni_media` 开发库。需要验证迁移时，在仓库根目录
创建专用的 `omni_media_test` 数据库，并使用名称以 `_test` 结尾的 URL：

```bash
docker compose exec postgres createdb -U omni -O omni omni_media_test
POSTGRES_TEST_URL=postgresql+psycopg://omni:omni_local@localhost:5432/omni_media_test \
  .venv/bin/python -m pytest tests/integration/test_postgres_migrations.py -v
```

测试只创建并清理它自己的随机 schema；不要把 `POSTGRES_TEST_URL` 指向开发或生产库。

> 凭证约束：本目录不包含任何密钥；LLM / 搜索 / 发布平台密钥一律由后端从环境变量读取。
