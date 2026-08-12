"""内容生产流水线的八个节点（SPEC §3.8）。

每个节点签名为 ``def node_xxx(state: PipelineState) -> dict``，
返回增量更新（LangGraph 会合并进 PipelineState），并更新 ``status``。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from datetime import datetime, timezone

from core.agents.images import get_image_generator
from core.agents.llm import LLMClient, get_llm
from core.agents.search import get_search_provider
from core.agents.state import PipelineState
from core.models.db import get_session
from core.models.entities import ContentJobRow
from core.models.schemas import (
    AccountConfig,
    DraftContent,
    JobStatus,
    JudgeScore,
    Material,
    MaterialKind,
    PostLanguage,
    Vertical,
)
from core.publishers.base import get_adapter
from core.publishers.xhs_errors import XhsPublishError, XhsPublishUnknownError
from core.storage.objects import ObjectStoreError, get_object_store, object_key

logger = logging.getLogger(__name__)

MAX_REVISE = 2
TITLE_MAX_LEN = 20
MIN_TAGS = 3
MAX_TAGS = 6
BODY_EXCERPT_LEN = 1200  # 起标题时喂给模型的正文长度上限
DEFAULT_IMAGE_TARGET = 4
MAX_IMAGE_TARGET = 9  # 小红书图文上限
SUBJECT_CANDIDATE_COUNT = 5
SUBJECT_NAME_MAX_LEN = 20  # 更长的基本是标题句而不是主体名
HISTORY_SUBJECTS_IN_PROMPT = 40  # 只把最近这些主体列给模型，避免撑爆 prompt
TRIVIA_MIN = 3
TRIVIA_MAX = 5
RESEARCH_LIMIT_PER_QUERY = 2

# 语言名用该语言自身书写，模型据此锁定输出语言。
LANGUAGE_NAMES: dict[PostLanguage, str] = {
    PostLanguage.ZH: "简体中文",
    PostLanguage.EN: "English",
    PostLanguage.JA: "日本語",
    PostLanguage.KO: "한국어",
}
# 模型不给标题/标签时的兜底，必须与成稿语言一致
FALLBACK_TITLES: dict[PostLanguage, str] = {
    PostLanguage.ZH: "今日冷知识分享",
    PostLanguage.EN: "Today's fun facts",
    PostLanguage.JA: "今日の豆知識",
    PostLanguage.KO: "오늘의 신기한 상식",
}
FALLBACK_TAGS: dict[PostLanguage, list[str]] = {
    PostLanguage.ZH: ["冷知识", "科普", "涨姿势"],
    PostLanguage.EN: ["funfacts", "science", "didyouknow"],
    PostLanguage.JA: ["豆知識", "雑学", "科学"],
    PostLanguage.KO: ["상식", "과학", "지식"],
}

# 每个垂类的「主体」长什么样。选题只到大类（动物、沙漠）就写不出具体内容，
# 所以这里把候选收敛到能独立成篇的单个对象。
SUBJECT_KINDS: dict[Vertical, str] = {
    Vertical.ANIMAL: (
        "一种具体的动物，物种级（例如非洲草原象、皇带鱼），"
        "不要给“哺乳动物”“深海鱼”这类大类"
    ),
    Vertical.GEOGRAPHY: (
        "一个有专名的具体地点或地貌（例如贝加尔湖、纳米布沙漠），"
        "不要给“沙漠”“峡谷”这类泛称"
    ),
    Vertical.CUSTOM: (
        "账号关键词范围内一个具体的单一对象，最好有专名，不要给宽泛的类别"
    ),
}
# 正文里必须交代的基本信息，否则容易通篇只有零散冷知识、读者不知道主体是什么。
BASIC_FACTS: dict[Vertical, str] = {
    Vertical.ANIMAL: "它是什么、属于哪一类、长相和体型、住在哪里、吃什么",
    Vertical.GEOGRAPHY: "它在哪里、长什么样、有多大、怎么形成的、那里的环境如何",
    Vertical.CUSTOM: "它是什么、什么来头、有哪些关键特点",
}
# 检索面：单查主体名拿回来的多是词条式简介，写不出冷知识，所以分成几路。
RESEARCH_ASPECTS: dict[Vertical, tuple[str, ...]] = {
    Vertical.ANIMAL: ("", " 外形 体型 分布 食性 习性", " 冷知识 有趣的事实"),
    Vertical.GEOGRAPHY: ("", " 位置 面积 成因 气候", " 冷知识 有趣的事实"),
    Vertical.CUSTOM: ("", " 基本介绍 主要特点", " 冷知识 有趣的事实"),
}


def _normalize_topic(topic: str) -> str:
    """选题归一化：去首尾空白、压缩内部空白、小写。"""
    return re.sub(r"\s+", " ", topic.strip()).lower()


def _topic_fingerprint(topic: str) -> str:
    """选题去重指纹：sha256(normalize(topic))。"""
    return hashlib.sha256(_normalize_topic(topic).encode("utf-8")).hexdigest()


def _historical_topics(account_name: str) -> list[str]:
    """该账号历史 ContentJobRow 写过的主体，新的在前。DB 不可用时返回空列表。"""
    try:
        with get_session() as session:
            rows = (
                session.query(ContentJobRow)
                .filter(ContentJobRow.account_name == account_name)
                .order_by(ContentJobRow.created_at.desc())
                .all()
            )
            return [row.topic for row in rows if row.topic]
    except Exception as exc:  # DB 未初始化等场景降级为不去重
        logger.warning("failed to load history topics: %s", exc)
        return []


def _historical_fingerprints(account_name: str) -> set[str]:
    """读取该账号历史 ContentJobRow 的 topic 指纹集合。DB 不可用时返回空集。"""
    return {_topic_fingerprint(topic) for topic in _historical_topics(account_name)}


def _image_urls(materials: list) -> list[str]:
    return [m.url for m in materials if m.kind == MaterialKind.IMAGE]


def _language_rule(language: PostLanguage) -> str:
    """写给模型的语言约束：素材语言不限，成稿必须统一。"""
    return (
        f"成稿语言必须是{LANGUAGE_NAMES[language]}："
        "参考资料可能是任何语言，但标题、正文、标签都只能用这一种语言书写，"
        "不要混入其他语言，也不要附带翻译（人名、地名、学名等专有名词可保留原文）。"
    )


def _truncate_title(title: str) -> str:
    """按平台上限截断；有空格的语言尽量断在词边界，别把单词切一半。"""
    if len(title) <= TITLE_MAX_LEN:
        return title
    clipped = title[:TITLE_MAX_LEN]
    head, separator, _ = clipped.rpartition(" ")
    if separator and len(head) >= TITLE_MAX_LEN // 2:
        return head.rstrip(" ,.;:-")
    return clipped


def _headline(
    llm: LLMClient,
    language: PostLanguage,
    subject: str,
    body: str,
) -> tuple[str, list[str]]:
    """用目标语言产出标题与标签。

    标题要点出主体，但不能照抄外文写法：素材与线索都不限语言，
    直接复用会让成稿语言不统一。模型没给可用结果时退回该语言的兜底文案。
    """
    system = (
        "你是一名资深新媒体编辑，为已写好的稿件起标题和标签。"
        f"{_language_rule(language)}"
        '以 JSON 输出：{"title": "...", "tags": ["...", "..."]}'
    )
    prompt = (
        f"本篇主体（可能带原文专名，仅供参考）：{subject}\n"
        f"正文：\n{body[:BODY_EXCERPT_LEN]}\n"
        f"要求：title 不超过 {TITLE_MAX_LEN} 个字符，要点出主体并带一个让人想点开的钩子，"
        "不加引号书名号；"
        f"tags 给 {MIN_TAGS}-{MAX_TAGS - 1} 个，不带 # 号。"
    )
    try:
        raw = llm.complete_json(system, prompt)
    except Exception as exc:  # 起标题失败不该让整条流水线失败
        logger.warning("headline: falling back to default title/tags: %s", exc)
        raw = {}

    title = str(raw.get("title") or "").strip().strip("《》“”\"'")
    if not title:
        title = FALLBACK_TITLES[language]
    llm_tags = raw.get("tags")
    return _truncate_title(title), llm_tags if isinstance(llm_tags, list) else []


def _clean_tags(candidates: list) -> list[str]:
    """去掉 # 前缀与空白，并按出现顺序去重。"""
    tags: list[str] = []
    for candidate in candidates:
        tag = str(candidate).strip().lstrip("#").strip()
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def _draft_tags(keywords: list[str], language: PostLanguage, llm_tags: list) -> list[str]:
    """账号关键词优先，再补模型给的标签；凑不满 3 个才用该语言的兜底标签。"""
    tags = _clean_tags([*keywords, *llm_tags])
    if len(tags) < MIN_TAGS:
        tags = _clean_tags([*tags, *FALLBACK_TAGS[language]])
    return tags[:MAX_TAGS]


def _build_draft(
    state: PipelineState,
    feedback: str | None = None,
) -> DraftContent:
    """按账号风格 + 素材生成 DraftContent（标题 ≤20 字、3-6 个 tags）。

    一篇稿件只写 ``state["topic"]`` 这一个主体：先交代基本信息，再讲冷知识。
    成稿的标题/正文/标签统一为 ``account.language``，与素材语言无关。
    """
    account = state["account"]
    subject = state.get("topic", "")
    materials = state.get("materials", [])
    language = account.language
    llm = get_llm()

    sources = "\n".join(
        f"- {m.caption or m.url}（{m.url}）"
        for m in materials
        if m.kind == MaterialKind.TEXT
    )
    system = (
        "你是一名擅长写单主体趣味科普的新媒体编辑。"
        "一篇稿件只讲一个主体，把它讲清楚也讲有趣；"
        "不要泛泛而谈，也不要顺带介绍别的主体。"
        f"账号风格要求：{account.style_prompt or '轻松有趣、口语化、易读'}。"
        f"{_language_rule(language)}"
    )
    prompt_parts = [
        f"本篇主体：{subject}（全文只写它）",
        f"垂类：{account.vertical.value}",
        "参考资料：",
        sources or "（无）",
        "正文结构：",
        f"1. 开头一两句用一个关于{subject}的反差或悬念抓住人，"
        "不要用“今天我们来聊聊”这类开场；",
        f"2. 接着一小段交代基本信息：{BASIC_FACTS[account.vertical]}，"
        "让没听说过的人也能跟上；",
        f"3. 然后写 {TRIVIA_MIN}-{TRIVIA_MAX} 条冷知识，"
        "每条先一句话给结论，再一两句说清为什么；",
        "4. 结尾用一个问题邀请读者留言。",
        "写法要求：",
        "口语化，像跟朋友聊天；讲尺寸和数量时拿日常事物打比方，不要只丢数字；",
        "不要写成论文或百科条目：不堆学名和文献，出现的专业名词用一句话解释清楚；",
        "每条冷知识都要具体到读者能转述给别人，"
        "不要“非常神奇”“令人惊叹”这类没有信息量的话；",
        "分段短句，适合手机阅读。",
    ]
    if feedback:
        prompt_parts.append(f"上一轮审核反馈，请据此改进：{feedback}")
    body = llm.complete(system, "\n".join(prompt_parts))

    title, llm_tags = _headline(llm, language, subject, body)

    return DraftContent(
        title=title,
        body=body,
        tags=_draft_tags(account.keywords, language, llm_tags),
        image_urls=_image_urls(materials),
    )


def _subject_name_rule(language: PostLanguage) -> str:
    """主体名的语言约束：与成稿一致，才能直接进标题。"""
    return (
        f"主体名用{LANGUAGE_NAMES[language]}书写"
        "（学名、地名等专有名词可保留原文）。"
    )


def _clean_subjects(raw: object) -> list[str]:
    """把模型返回的候选收敛成可用的主体名，按出现顺序去重。

    只留短的裸名字：模型偶尔会返回整句标题或带书名号的写法，
    那种东西一旦当成主体，正文又会退回到"什么都提一句"。
    """
    if not isinstance(raw, list):
        return []
    subjects: list[str] = []
    for item in raw:
        name = str(item).strip().strip("《》“”\"'、,.。!！?？")
        if not name or len(name) > SUBJECT_NAME_MAX_LEN:
            continue
        if name not in subjects:
            subjects.append(name)
    return subjects


def _search_hints(account: AccountConfig) -> list[str]:
    """搜索结果只作为选题灵感，不再直接当选题用。"""
    try:
        return get_search_provider().search_topics(account.keywords, limit=5)
    except Exception as exc:  # 没有线索也能选题，不该让流水线断在这里
        logger.warning("discover: hint search failed: %s", exc)
        return []


def _subject_candidates(
    llm: LLMClient,
    account: AccountConfig,
    used: list[str],
    hints: list[str],
) -> list[str]:
    """让模型在账号关键词范围内挑出若干个明确主体，一个主体够写一篇。"""
    system = (
        "你是科普账号的选题编辑，负责决定下一篇稿件写哪一个主体。"
        f"每个候选必须是{SUBJECT_KINDS[account.vertical]}。"
        "只输出主体名本身，不要加书名号或标点，也不要写成标题、问句。"
        f"{_subject_name_rule(account.language)}"
        '以 JSON 输出：{"subjects": ["...", "..."]}'
    )
    prompt_parts = [
        f"账号垂类：{account.vertical.value}",
        f"账号关键词（选题范围）：{'、'.join(account.keywords) or '（无）'}",
        f"给 {SUBJECT_CANDIDATE_COUNT} 个互不相同的候选，越有故事可讲的排越前。",
    ]
    if hints:
        hint_text = "\n".join(f"- {hint}" for hint in hints)
        prompt_parts.append(f"检索到的线索（仅供参考，不要照抄标题）：\n{hint_text}")
    if used:
        prompt_parts.append(
            "以下主体已经写过，必须避开："
            + "、".join(used[:HISTORY_SUBJECTS_IN_PROMPT])
        )
    try:
        raw = llm.complete_json(system, "\n".join(prompt_parts))
    except Exception as exc:  # 选不出主体时退回关键词，不该让流水线断掉
        logger.warning("discover: subject selection failed: %s", exc)
        return []
    return _clean_subjects(raw.get("subjects"))


def node_discover(state: PipelineState) -> dict:
    """选题：在账号关键词范围内挑出候选主体，一篇稿件只写一个主体。

    这里刻意不再把搜索结果的网页标题当选题——那些标题宽泛、常是外文，
    落到正文就成了"什么都提一句"的泛泛而谈；搜索只用来给模型提供线索。
    检索仍不限语言（外文信息源常常更全），成稿语言由 draft 阶段统一。
    """
    account = state["account"]
    candidates = _subject_candidates(
        get_llm(),
        account,
        used=_historical_topics(account.name),
        hints=_search_hints(account),
    )
    if not candidates:  # 兜底，保证流水线可继续
        candidates = list(account.keywords[:SUBJECT_CANDIDATE_COUNT])
        logger.info("discover: no subject from the model, falling back to keywords")
    logger.info("discover: %d subject candidates: %s", len(candidates), candidates)
    return {"topic_candidates": candidates, "status": JobStatus.RESEARCHING}


def node_dedup(state: PipelineState) -> dict:
    """去重：与历史主体指纹比对，选中第一个没写过的；全部重复则加日期后缀。"""
    account = state["account"]
    candidates = state.get("topic_candidates", [])
    if not candidates:
        return {"status": JobStatus.FAILED, "error": "no topic candidates"}

    history = _historical_fingerprints(account.name)
    selected: str | None = None
    for topic in candidates:
        if _topic_fingerprint(topic) not in history:
            selected = topic
            break
    if selected is None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        selected = f"{candidates[0]}（{today}）"
        logger.info("dedup: all candidates duplicated, append date suffix")
    logger.info("dedup: selected topic %r", selected)
    return {"topic": selected, "status": JobStatus.RESEARCHING}


def _research_queries(subject: str, vertical: Vertical) -> list[str]:
    """围绕主体的检索式：基本信息与趣味事实各来一路。"""
    return [f"{subject}{aspect}" for aspect in RESEARCH_ASPECTS[vertical]]


def node_research(state: PipelineState) -> dict:
    """检索资料：围绕主体分几路检索基本信息与冷知识，累积进 materials。"""
    account = state["account"]
    subject = state.get("topic", "")
    provider = get_search_provider()
    known = {material.url for material in state.get("materials", [])}
    texts: list[Material] = []
    for query in _research_queries(subject, account.vertical):
        try:
            found = provider.search_text(query, limit=RESEARCH_LIMIT_PER_QUERY)
        except Exception as exc:  # 一路失败不该连坐其他几路已拿到的资料
            logger.warning("research: search failed for %r: %s", query, exc)
            continue
        for material in found:
            if material.url in known:
                continue
            known.add(material.url)
            texts.append(material)
    materials = list(state.get("materials", [])) + texts
    logger.info("research: +%d text materials", len(texts))
    return {"materials": materials, "status": JobStatus.RESEARCHING}


def _image_target_count() -> int:
    """每篇稿件的目标配图数，夹在 1..9（小红书图文上限）之间。"""
    raw = os.environ.get("OMNI_IMAGE_TARGET_COUNT", "").strip()
    if not raw:
        return DEFAULT_IMAGE_TARGET
    try:
        return max(1, min(MAX_IMAGE_TARGET, int(raw)))
    except ValueError:
        logger.warning("ignoring invalid OMNI_IMAGE_TARGET_COUNT=%r", raw)
        return DEFAULT_IMAGE_TARGET


def _image_prompt(account: AccountConfig, topic: str) -> str:
    """生图提示词。

    模型渲染文字容易出错，所以明确要求画面不带任何文字；标题文案由稿件本身承载。
    """
    subject = topic or "、".join(account.keywords)
    return (
        f"社交媒体图文配图。画面主体：{subject}，只画这一个主体，不要做多图拼贴。"
        f"垂类：{account.vertical.value}。"
        f"视觉风格：{account.style_prompt or '干净明亮、真实质感、主体突出'}。"
        "竖版构图，主体居中，背景简洁；"
        "画面中不要出现任何文字、字幕、水印或 logo。"
    )


def _generate_images(
    account: AccountConfig, topic: str, count: int
) -> list[Material]:
    """用生图补齐缺口。

    生成结果是字节流，必须落到对象存储才能被审核页展示和发布时下载；
    缺 Key 或没配存储就安静跳过，配图少不该让整条流水线失败。
    """
    generator = get_image_generator()
    store = get_object_store()
    if generator is None or store is None:
        logger.info(
            "collect_images: generation skipped (generator=%s, store=%s)",
            generator is not None,
            store is not None,
        )
        return []

    prompt = _image_prompt(account, topic)
    try:
        generated = generator.generate(prompt, count=count)
    except Exception as exc:
        logger.warning("collect_images: image generation failed: %s", exc)
        return []

    materials: list[Material] = []
    for image in generated:
        try:
            url = store.put(
                object_key("generated", image.data, image.content_type),
                image.data,
                image.content_type,
            )
        except ObjectStoreError as exc:
            logger.warning("collect_images: storing a generated image failed: %s", exc)
            continue
        materials.append(
            Material(
                kind=MaterialKind.IMAGE,
                url=url,
                source=image.model,
                license="ai-generated",
                caption=f"AI 生成配图：{topic}" if topic else "AI 生成配图",
            )
        )
    return materials


def node_collect_images(state: PipelineState) -> dict:
    """图片采集：先检索外链图片，不足目标数量时用生图补齐。"""
    account = state["account"]
    topic = state.get("topic", "")
    target = _image_target_count()
    provider = get_search_provider()
    images = provider.search_images(topic, limit=target)
    if len(images) < target:
        images = images + _generate_images(account, topic, target - len(images))
    materials = list(state.get("materials", [])) + images
    logger.info(
        "collect_images: +%d image materials (target %d)", len(images), target
    )
    return {"materials": materials, "status": JobStatus.DRAFTING}


def node_draft(state: PipelineState) -> dict:
    """初稿生成：LLM 按 style_prompt + materials 生成 DraftContent。"""
    draft = _build_draft(state)
    logger.info("draft: title=%r, %d tags, %d images", draft.title, len(draft.tags), len(draft.image_urls))
    return {"draft": draft, "status": JobStatus.REVIEWING}


def node_judge(state: PipelineState) -> dict:
    """LLM 审核：三维打分；不通过转 revise（≤2 次），超限 FAILED，通过转人工或发布。

    打分调不通（超时、限流、返回的 JSON 不成形）时不丢稿：稿子已经写好了，
    但没过机审也不能自动发出去，所以一律转人工，由控制台决定放行还是重写。
    """
    account = state["account"]
    draft = state["draft"]
    revise_count = state.get("revise_count", 0)
    llm = get_llm()

    system = (
        "你是内容审核 judge。从事实准确性(accuracy)、平台风格契合度(style)、"
        "合规风险(compliance)三个维度按 0-10 打分，给出 feedback 与是否通过(passed)。"
        "style 还要一并考察：是否全程围绕指定主体展开（跑题或并列多个主体记 0 分、"
        "passed 为 false）、是否交代了主体的基本信息、"
        f"是否有 {TRIVIA_MIN} 条以上具体到能转述的冷知识而不是空话、"
        "是否口语化而不是学术腔或百科条目。"
        "标题或正文没有使用要求的成稿语言时，style 记 0 分、passed 为 false，"
        "并在 feedback 中指出应改用哪种语言。"
        "feedback 要写清楚下一版该怎么改。"
        "以 JSON 输出：{\"accuracy\":..,\"style\":..,\"compliance\":..,\"feedback\":..,\"passed\":..}"
    )
    prompt = (
        f"本篇主体：{state.get('topic', '')}\n"
        f"标题：{draft.title}\n"
        f"正文：\n{draft.body}\n"
        f"标签：{'、'.join(draft.tags)}\n"
        f"要求的成稿语言：{LANGUAGE_NAMES[account.language]}\n"
        f"账号风格要求：{account.style_prompt or '无'}"
    )
    try:
        judge = JudgeScore(**llm.complete_json(system, prompt))
    except Exception as exc:
        logger.warning("judge: scoring unavailable, handing over to a human: %s", exc)
        return {
            "status": JobStatus.AWAITING_HUMAN,
            "error": f"judge unavailable: {type(exc).__name__}: {exc}"[:500],
        }
    logger.info(
        "judge: passed=%s accuracy=%.1f style=%.1f compliance=%.1f",
        judge.passed, judge.accuracy, judge.style, judge.compliance,
    )

    update: dict = {"judge": judge}
    if not judge.passed:
        if revise_count < MAX_REVISE:
            update["status"] = JobStatus.REVISE
        else:
            update["status"] = JobStatus.FAILED
            update["error"] = "judge failed after max revise"
    else:
        update["status"] = JobStatus.AWAITING_HUMAN if account.human_review else JobStatus.PUBLISHING
    return update


def node_revise(state: PipelineState) -> dict:
    """重写：revise_count+1，把 judge.feedback 拼入 prompt 重新生成 draft。"""
    revise_count = state.get("revise_count", 0) + 1
    judge = state.get("judge")
    feedback = judge.feedback if judge else None
    draft = _build_draft(state, feedback=feedback)
    logger.info("revise: count=%d", revise_count)
    return {"draft": draft, "revise_count": revise_count, "status": JobStatus.REVIEWING}


def node_publish(state: PipelineState) -> dict:
    """发布：XHS 的未知结果进入人工告警，其他安全错误标记失败。"""
    account = state["account"]
    draft = state["draft"]
    job_id = state["job_id"]
    adapter = get_adapter(account.platform, account.name)
    try:
        result = adapter.publish(draft, job_id)
    except XhsPublishUnknownError as exc:
        return {"status": JobStatus.ALERT, "error": exc.safe_message}
    except XhsPublishError as exc:
        return {"status": JobStatus.FAILED, "error": exc.safe_message}
    logger.info("publish: success=%s post_id=%s", result.success, result.platform_post_id)
    if result.success:
        return {
            "publish_result": result,
            "status": JobStatus.PUBLISHED,
            "error": None,
        }
    return {
        "publish_result": result,
        "status": JobStatus.FAILED,
        "error": result.error or "publish failed",
    }
