"""跨模块唯一数据格式（Pydantic DTO，SPEC §3.1）。"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel


class Platform(str, Enum):
    XHS = "xhs"
    DOUYIN = "douyin"
    MOCK = "mock"


class Vertical(str, Enum):
    ANIMAL = "animal"
    GEOGRAPHY = "geography"
    CUSTOM = "custom"


class PostLanguage(str, Enum):
    """成稿语言。检索不受此限制，只约束最终发布的标题/正文/标签。"""

    ZH = "zh"
    EN = "en"
    JA = "ja"
    KO = "ko"


class JobStatus(str, Enum):
    PENDING = "pending"
    RESEARCHING = "researching"
    DRAFTING = "drafting"
    REVIEWING = "reviewing"
    REVISE = "revise"
    AWAITING_HUMAN = "awaiting_human"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"
    ALERT = "alert"


class SessionStatus(str, Enum):
    MISSING = "missing"
    VALID = "valid"
    EXPIRED = "expired"
    LOGIN_IN_PROGRESS = "login_in_progress"
    ERROR = "error"


class LoginStatus(str, Enum):
    PENDING = "pending"
    WAITING_FOR_USER = "waiting_for_user"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class MaterialKind(str, Enum):
    TEXT = "text"
    IMAGE = "image"


class Material(BaseModel):
    kind: MaterialKind
    url: str  # 文本资料为来源页 URL，图片为图片 URL
    source: str  # 来源名（如 "mock-search"）
    license: str = "unknown"
    caption: str = ""


class DraftContent(BaseModel):
    title: str  # ≤20 字
    body: str
    tags: list[str]
    image_urls: list[str]


class JudgeScore(BaseModel):
    accuracy: float  # 0-10
    style: float  # 0-10
    compliance: float  # 0-10
    feedback: str
    passed: bool


class AccountConfig(BaseModel):
    name: str
    platform: Platform
    vertical: Vertical
    keywords: list[str]
    cron: str  # 标准 5 段 cron
    style_prompt: str = ""
    human_review: bool = False
    max_posts_per_day: int = 1
    # 默认中文：已有账号的 config_json 里没有该字段，读回时按默认值补齐
    language: PostLanguage = PostLanguage.ZH


class CredentialPublic(BaseModel):
    """Credential metadata that is safe to expose outside the security layer."""

    account_name: str
    platform: Platform
    login_identifier_masked: str | None = None
    session_status: SessionStatus
    session_updated_at: datetime | None = None
    last_login_error: str | None = None


class CredentialSecrets(BaseModel):
    """Decrypted credentials for internal services only; never serialize in an API."""

    account_name: str
    platform: Platform
    login_identifier: str | None = None
    password: str | None = None
    storage_state: dict | None = None


class InteractiveLoginPublic(BaseModel):
    """Operator-safe progress for a human-assisted interactive login."""

    login_id: str
    account_name: str
    status: LoginStatus
    error: str | None = None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None


class PublishResult(BaseModel):
    success: bool
    platform_post_id: str | None = None
    error: str | None = None
    published_at: datetime | None = None


class Metrics(BaseModel):
    likes: int = 0
    collects: int = 0
    comments: int = 0
    shares: int = 0
