# XHS MVP 手工冒烟测试

本 runbook 面向本地开发环境。它会打开真实的小红书网页并创建一条真实测试笔记；
只能由获授权的操作员执行，且必须使用专用的 XHS 测试账号。不要使用个人、生产或
客户账号，也不要在终端、工单、截图或日志中复制密码、Cookie 或 Playwright storage
state。

## 准备

1. 从仓库根目录准备并启动本地依赖：

   ```bash
   cp .env.example .env
   docker compose up -d postgres
   .venv/bin/alembic upgrade head
   .venv/bin/playwright install chromium
   .venv/bin/uvicorn apps.api.main:app --reload
   ```

2. 在 `.env` 中设置一个安全的 `OMNI_CREDENTIAL_KEY`，并确认 `DATABASE_URL` 指向本地
   Compose PostgreSQL。不要提交 `.env`。
3. 确认 `configs/accounts.yaml` 中有一个平台为 `xhs` 的专用测试账号名称；以下用
   `<test-account>` 表示它。启动 API 后，`GET /accounts` 可用于确认名称。
4. 在另一个终端启动管理台：

   ```bash
   cd apps/web
   VITE_API_BASE=http://localhost:8000 npm run dev
   ```

## 冒烟清单

按顺序执行，并为每项记录时间、测试账号、`job_id` 与结果；记录中不得包含任何秘密值。

1. **保存凭证。** 在 Accounts 页面为 `<test-account>` 保存测试账号标识和密码，或向
   `POST /accounts/<test-account>/credentials` 发送凭证。随后用
   `GET /accounts/<test-account>/credentials` 确认仅返回脱敏元数据，绝不返回密码或
   `storage_state`。
2. **完成有头登录。** 从 Accounts 页面启动 XHS 登录，或调用
   `POST /accounts/<test-account>/xhs/login`。在打开的浏览器中由操作员完成 QR 或 SMS
   验证；轮询 `GET /accounts/<test-account>/xhs/login/<login_id>`，直至状态为
   `succeeded`。超时或失败时停止，不要反复自动重试。
3. **验证加密落库。** 只在本地开发数据库中检查 `account_credentials`：

   ```sql
   SELECT login_identifier_encrypted, password_encrypted, storage_state_encrypted,
          session_status
   FROM account_credentials
   WHERE account_name = '<test-account>';
   ```

   确认三个加密字段均不是可读的账号、密码或 JSON Cookie 内容，且会话状态为 `valid`。
   不要将查询结果复制到日志或问题单。
4. **刷新过期会话。** 使该测试账号的会话进入过期状态（仅限本地测试数据），然后从
   Accounts 页面再次执行有头 QR/SMS 登录。确认新的登录成功后，凭证元数据恢复为
   `valid`，并且没有暴露 storage state。
5. **发布一条测试笔记。** 创建或选择一个已审核、准备发布的测试 job，使用 1–9 张
   已获授权的测试图片，并发布内容清晰标识为测试。记录其 `job_id` 和平台笔记 ID。
   不要发布到非测试账号。
6. **验证幂等。** 使用相同的 `job_id` 再次执行发布动作。确认小红书上只有一条对应
   测试笔记，并且 `publish_records` 中只有一条该 `job_id` 的记录：

   ```sql
   SELECT job_id, platform_post_id
   FROM publish_records
   WHERE job_id = '<job-id>';
   ```

7. **模拟失效状态。** 仅更新本地测试账号的会话状态为过期，然后尝试发布另一个专用
   测试 job。确认不创建平台笔记，job 进入失败/需人工处理状态，且前端提示重新登录；
   完成后重新走第 4 步恢复会话。
8. **中断后不自动重试。** 对一个新的专用测试 job，在页面提交动作已经发送后中断
   浏览器或网络连接。确认 job 变为 `ALERT`，保留人工处理信息，并且没有自动重试。
   在确认平台是否已创建笔记之前，不要重新发布该 job；按 runbook 记录交由人工处理。

## 清理

1. 删除测试笔记（如平台允许），并从本地数据库删除仅属于这次测试的 job、发布记录和
   测试凭证；操作前再次核对测试账号与 `job_id`。
2. 停止本地服务但保留 Compose 命名卷和数据库数据：

   ```bash
   docker compose stop
   ```

3. 不要运行 `docker compose down -v`，也不要删除 `postgres_data` 卷；这些操作会丢失
   本地数据库数据。妥善保管 `.env`，不要将其加入版本控制。
