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
   Compose PostgreSQL。上述从仓库根目录运行的 Python/Alembic 命令会自动读取 `.env`
   （已导出的环境变量优先）；不要提交 `.env`。
3. 在管理台 Accounts 页面点击「添加账号」创建一个平台为 `xhs` 的专用测试账号（或
   `POST /accounts`）；以下用 `<test-account>` 表示它的名称。`GET /accounts` 可用于确认名称。
4. 在另一个终端启动管理台：

   ```bash
   cd apps/web
   npm run dev
   ```

   默认 `/api` Vite 代理会连接本地 API。若改用
   `VITE_API_BASE=http://localhost:8000` 直接连接，后端只允许明确配置的本地 CORS
   来源，不能使用通配符。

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
3. **验证加密落库。** 只在本地开发数据库中检查 `account_credentials`。以下查询只返回
   布尔检查结果，绝不选择、显示或复制任何加密字段：

   ```sql
   SELECT account_name, platform, session_status,
          login_identifier_encrypted LIKE 'v1:gAAAAA%' AS login_identifier_is_ciphertext,
          password_encrypted LIKE 'v1:gAAAAA%' AS password_is_ciphertext,
          storage_state_encrypted LIKE 'v1:gAAAAA%' AS storage_state_is_ciphertext
   FROM account_credentials
   WHERE account_name = '<test-account>' AND platform = 'xhs';
   ```

   确认恰好一行、三个布尔值均为 `t`、会话状态为 `valid`。不要改成选择加密字段本身，
   也不要将任何凭证值复制到终端历史、日志或问题单。
4. **刷新过期会话。** 此操作只能用于专用测试账号。先用 psql 连接本地 `omni_media`
   数据库并传入账号名：

   ```bash
   docker compose exec -it postgres psql -U omni -d omni_media \
     -v account_name='<test-account>'
   ```

   然后在同一个 psql 会话中执行以下窄范围事务；查询不得包含任何加密字段：

   ```sql
   BEGIN;
   SELECT account_name, platform, session_status
   FROM account_credentials
   WHERE account_name=:'account_name' AND platform='xhs';

   UPDATE account_credentials
   SET session_status='expired'
   WHERE account_name=:'account_name' AND platform='xhs';
   ```

   `SELECT` 必须恰好返回专用测试账号的一行，且 psql 必须报告 `UPDATE 1`。如果账号、
   平台或行数有任何意外，立即执行 `ROLLBACK;` 并停止；不要尝试扩大 `WHERE` 条件。
   只有结果完全符合预期时才执行 `COMMIT;`。随后从 Accounts 页面再次执行有头 QR/SMS
   登录，确认成功后凭证元数据恢复为 `valid`，且没有暴露 storage state。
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

7. **模拟失效状态。** 仅按第 4 步的窄范围事务更新本地专用测试账号，然后尝试发布另一个
   专用测试 job。确认不创建平台笔记，job 进入失败/需人工处理状态，且前端提示重新登录；
   完成后重新走第 4 步的有头登录恢复会话。
8. **验证提交后的未知结果（不执行真实平台提交）。** 无需启动浏览器、API 或发布
   worker，也无需中断任何浏览器、进程或网络。改为在仓库根目录运行以下受控故障注入
   回归测试：

   ```bash
   .venv/bin/python -m pytest \
     tests/test_xhs_adapter.py::test_unknown_outcome_is_not_persisted_as_success_and_alerts_pipeline -v
   ```

   该测试从 `PENDING` job 开始，调用一次 `node_publish()`；假 page driver 模拟“提交已
   尝试但结果未知”。它断言该 driver 确实被调用、没有 `publish_records` 成功记录、job
   持久化为 `ALERT`，且返回给人工处理的错误信息不含内部细节。它不启动浏览器、不访问
   小红书、也不创建真实笔记。真实平台提交后的未知状态只能按人工对账流程处理：禁止自动
   重试或再次提交同一 `job_id`，并记录证据后交由人工核对。

## 清理

1. 删除测试笔记（如平台允许），并从本地数据库删除仅属于这次测试的 job、发布记录和
   测试凭证；操作前再次核对测试账号与 `job_id`。
2. 停止本地服务但保留 Compose 命名卷和数据库数据：

   ```bash
   docker compose stop
   ```

3. 不要运行 `docker compose down -v`，也不要删除 `postgres_data` 卷；这些操作会丢失
   本地数据库数据。妥善保管 `.env`，不要将其加入版本控制。
