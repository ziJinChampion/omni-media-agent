# 架构设计 — omni-media-agent

## 1. 设计目标

| 目标 | 说明 |
| --- | --- |
| 多账号矩阵 | 一个平台托管 N 个垂类账号（动物科普、地理科普……），配置化扩展，不为新账号写新代码 |
| 全链路自动化 | 选题 → 素材 → 生成 → 审核 → 发布 → 数据回流，无人值守跑通；保留人工审核开关 |
| 平台可插拔 | 发布渠道（小红书/抖音/……）通过 adapter 抽象接入，新增平台 = 新增一个 adapter |
| 可观测可回放 | 每个内容工单（ContentJob）全生命周期状态持久化，失败可重试、过程可审计 |

## 2. 核心域模型

```
Account（账号）
├── id, platform(xhs/douyin), nickname, vertical(垂类: 动物/地理/…)
├── credential_ref（加密凭证引用）
├── config: 发布频率、时段、风格模板、是否需人工审核
└── status: active / paused / risk_controlled

ContentJob（内容工单，一次"选题→发布"的完整执行）
├── id, account_id, status（状态机，见 §4）
├── topic（本篇的唯一主体 + 去重指纹）
├── materials[]（文本资料、图片素材，含来源 URL 与溯源信息）
├── draft（标题/正文/标签/配图，多版本）
├── judge_score（准确性/吸引力/合规 三项评分 + 评语）
└── publish_result（平台、时间、回执、失败原因）

JobStatusEvent（状态流水，append-only）
├── job_id, status, note（阶段名）, error
└── created_at

PublishRecord（发布记录 & 互动数据回流）
├── job_id, platform_post_id, published_at
└── metrics: likes / collects / comments / shares（定时抓取回流）
```

## 3. 内容生产流水线（Content Agent）

采用编排式多节点流水线（可用 LangGraph / 自研状态机实现），节点间通过持久化状态传递：

```
discover(选题) → dedup(去重) → research(资料检索)
      → collect_images(图片采集) → draft(初稿生成)
      → judge(LLM审核) ──不合格──→ revise(重写，≤2次)
      └──合格──→ human_review?(可选人工闸) → publish(发布)
```

各节点职责：

1. **discover 选题**：一篇稿件只写一个明确主体（动物号 → 一个物种，如「非洲草原象」；地理号 → 一个有专名的地点或地貌）。由 LLM 在账号关键词范围内挑候选主体，垂类决定主体粒度，历史已写主体作为排除项一并给模型；搜索源（搜索引擎/热点榜/RSS）的结果只作为线索，不再直接当选题——网页标题宽泛且常是外文，落到正文就成了泛泛而谈。模型选不出时退回账号关键词，不阻断流水线。
2. **dedup 去重**：对主体做指纹，与该账号历史已发主体比对，命中就换下一个候选；全部重复时加日期后缀。
3. **research 检索**：围绕主体分几路检索（主体本身、基本信息面、冷知识面），按 URL 去重后累积；单查主体名多是词条式简介，写不出冷知识。某一路失败只丢那一路的结果。
4. **collect_images 图片**：先按选题检索图片外链（Tavily `include_images`，只收 https），不足目标数量（默认 4，`OMNI_IMAGE_TARGET_COUNT`，上限 9）时用 GPT Image（默认 `gpt-image-2`）补齐，并记录来源与授权信息（检索图 `license=unknown`，生成图 `license=ai-generated`）。生图接口只返回 base64，字节流写入对象存储（本地 MinIO）后才带着 URL 进流水线；未配 `OMNI_IMAGE_API_KEY` 或未配存储时只用检索结果，不阻断流水线。
5. **draft 生成**：按账号风格模板生成（标题 ≤ 20 字带钩子并点出主体、正文分段、3-6 个标签、配图顺序）。正文体裁固定为单主体趣味科普：悬念开头 → 一段基本信息（垂类决定要交代哪些方面）→ 3-5 条具体到能转述的冷知识 → 结尾互动提问；要求口语化打比方，禁止论文腔与堆学名。成稿语言由账号的 `language` 决定（默认 `zh`）：discover/research/collect_images 不做语言过滤（外文信息源常常更全），但标题、正文、标签必须统一为该语言，外文写法不得直接用作标题或标签。
6. **judge 审核**：LLM-as-Judge 三维度打分（事实准确性 vs 检索资料、平台风格契合度、合规风险词），任一维度低于阈值进入 revise，最多重写 2 次，仍不合格转人工。打分调不通（超时、限流、JSON 不成形）时不丢稿也不放行，一律转人工并把原因写进 `error`。风格维度同时卡主体聚焦（跑题或并列多个主体直接打回）、基本信息是否交代、冷知识是否具体、是否口语化；语言与账号 `language` 不一致的稿子同样按风格不合格打回。
7. **publish 发布**：调用对应平台 adapter。发布不自动重试——小红书提交结果不确定时重试会重复发帖，因此未知结果一律转 ALERT 等人工确认；确定失败（如登录态过期）由人工在控制台重发，见 §4。

## 4. ContentJob 状态机

```
PENDING → RESEARCHING → DRAFTING → REVIEWING
   → REVISE（回 DRAFTING）
   → AWAITING_HUMAN（开启人工审核时）
   → PUBLISHING → PUBLISHED
   → FAILED（任意节点失败）/ ALERT（发布结果未知，需人工确认）
```

**状态实时可见**：流水线按节点流式执行（`pipeline.stream`），每个节点产出的状态立刻写回 `content_jobs.status`，并向 `job_status_events` 追加一条带阶段名（选题发现 / 资料检索 / 初稿生成 …）的记录。控制台因此能看到工单当前真正卡在哪一步，而不是等整条流水线跑完才从 PENDING 跳到终态；`GET /jobs/{id}` 的 `history` 就是这张表。已被发布 adapter 认领（`publish_claim_token`）或已进入终态的工单不接受流水线侧改写，避免竞争中的落败 worker 覆盖权威结果。

**失败重试**：`POST /jobs/{id}/retry` 用工单已生成的草稿重新发布一次，`retry_count` 累加。只有 FAILED 可重试；已有 `publish_records` 的工单、以及 ALERT（帖子可能已发出去）一律拒绝。小红书账号在重试前先校验登录态，登录态失效时直接返回 409 提示先扫码登录，不白跑一次浏览器。

节点抛异常时从 LangGraph 检查点取回最后一次成功的状态再落库，主体、素材、草稿不会随异常一起丢掉。LLM 调用本身在客户端层面重试：读超时、连接中断与 429/5xx 按指数退避重试 3 次（`OMNI_LLM_TIMEOUT` 调单次超时，默认 120 秒），4xx 拒绝不重试。

## 5. 账号矩阵管理（Account Hub）

- **凭证安全**：Cookie / token 使用对称加密（如 Fernet / KMS）落库，密钥通过环境变量注入，仓库零明文。
- **风控策略**：每账号独立的发布频率上限、时段窗口、随机抖动；发布后间隔随机化，降低行为特征。
- **账号健康**：发布失败率、登录态有效性、平台风控信号（验证/限流）聚合为健康分，低于阈值自动暂停并告警。

## 6. 发布适配层（Publisher Adapter）

```python
class PublisherAdapter(Protocol):
    def check_session(self, credential) -> bool: ...
    def publish(self, credential, draft: Draft) -> PublishResult: ...
    def fetch_metrics(self, credential, post_id) -> Metrics: ...
```

平台实现注意点：
- 小红书 / 抖音无公开内容发布 API，通常走 web 端自动化（Playwright）或第三方开放平台，需自行评估稳定性与合规性。
- adapter 必须实现幂等：同一 ContentJob 重复调用 publish 不产生重复帖子（以 job_id 做发布前检查）。
- 配图落盘按来源区分信任边界：检索来的外链是不可信输入，只走带 SSRF 校验的下载（仅公网 https）；自有对象存储里的图片用存储客户端直接读取，不为了支持本地 MinIO（http + 回环地址）放宽外链校验。两类图片都要校验体积与真实格式。

## 7. 调度（Scheduler）

- 每账号一条 cron 配置（如 `0 9 * * *` 每日 9 点），触发创建 ContentJob 入队。
- 队列 + worker 模式（如 Celery / Dramatiq / 轻量自研），worker 并发执行多个账号的流水线。
- 错峰：同一批次多账号任务加入随机延迟（5-30 分钟）。

## 8. 技术选型建议

| 模块 | 建议 |
| --- | --- |
| 语言/框架 | Python 3.12 + FastAPI（管理台 API） |
| Agent 编排 | LangGraph（Checkpoint 持久化天然契合状态机） |
| 任务队列 | PostgreSQL + 轻量队列（或 Dramatiq + Redis） |
| 存储 | PostgreSQL（业务数据） + S3 兼容对象存储（本地 MinIO，存生成的图片素材） |
| 搜索 | Tavily / SerpAPI / 自采搜索源 |
| 生图 | OpenAI GPT Image（默认 `gpt-image-2`），产物落对象存储 |
| 浏览器自动化 | Playwright（发布 adapter） |
| 前端 | Next.js 管理台（账号管理、审核队列、数据看板） |

## 9. 目录结构（规划）

```
omni-media-agent/
├── apps/
│   ├── api/            # FastAPI 管理台后端
│   ├── worker/         # 流水线 worker
│   └── web/            # 管理台前端
├── core/
│   ├── agents/         # 流水线节点（discover/research/draft/judge/…）
│   ├── publishers/     # 平台 adapter
│   ├── scheduler/      # cron 调度
│   ├── storage/        # 图片对象存储（MinIO / S3 兼容）
│   └── models/         # 域模型 & DB schema
├── configs/
│   └── accounts.yaml   # 账号字段示例（运行时账号存 DB，登录态加密存 DB）
└── docs/
```

## 10. 风险与合规

- 平台风控：自动化发布存在账号封禁风险，频率控制 + 人工抽检是底线。
- 内容合规：图片版权、事实准确性（Judge 节点 + 来源溯源）、广告法敏感词。
- 服务条款：本项目定位技术研究，实际商用前需评估各平台 ToS。
