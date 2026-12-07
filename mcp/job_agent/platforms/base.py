"""平台层公共接口（见 docs/ARCHITECTURE.md）。

每个平台一个目录 mcp/platforms/<平台>/：
  pages.py   选择器与解析（纯函数，夹具单测）
  apply.py   投递适配器，实现 engine.adapters.PlatformAdapter，构造参数 (browser: browser.base.Browser, settings)
  replies.py 回复抓取，实现下面的 ReplySource
平台值：boss / zhilian / liepin / 51job（目录名 job51）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Generator, Literal, Protocol, runtime_checkable

from job_agent.browser.base import Space

from job_agent.platforms.spec import Platform
Direction = Literal["incoming", "outgoing", "system"]


@dataclass(frozen=True)
class ReplyEvent:
    platform: Platform
    message_id: str            # 原站稳定消息 ID；拿不到就不产出事件
    platform_job_id: str       # 原站岗位或稳定会话 ID；已确认招聘来源可关联入站占位岗位
    company: str
    job_title: str
    direction: Direction       # 只有 incoming 会推 TG
    body: str                  # 原文，不截断
    occurred_at: float         # UTC epoch 秒
    chat_url: str = ""
    extra: dict = field(default_factory=dict)  # 不放 HR 姓名、手机号


@dataclass(frozen=True)
class ConversationSummary:
    conversation_id: str
    last_message_id: str       # Stable platform ID, or explicitly prefixed summary fingerprint
    unread_count: int
    last_time: float | None = None


@runtime_checkable
class ReplyCursor(Protocol):
    baseline: bool
    selected: int
    def select(self, summary: ConversationSummary) -> bool: ...
    def acknowledge(self, summary: ConversationSummary) -> None: ...


@runtime_checkable
class ReplySource(Protocol):
    platform: Platform

    def fetch(self, space: Space, *, since: float | None = None, cursor: ReplyCursor | None = None) -> list[ReplyEvent]:
        """只读：打开聊天列表，返回 since 之后的消息（含 outgoing/system，由监听层过滤）。
        自己开临时页、用完关掉；不点「聊一聊」、不发消息、不标记已读以外的副作用。"""


# ---- 采集 ----

@dataclass(frozen=True)
class JobListing:
    """搜索结果列表里的一条岗位。字段名对齐 store.upsert_job。"""
    platform: Platform
    platform_job_id: str       # 原站稳定岗位 ID，去重键 (platform, platform_job_id)
    url: str
    company: str
    title: str
    city: str = ""
    salary: str = ""           # 原文，例如 "15-24K·14薪"
    extra: dict = field(default_factory=dict)  # 经验、学历、公司规模等
    hr_name: str = ""
    hr_title: str = ""
    hr_id: str = ""
    hr_activity: str = "unknown"
    hr_activity_raw: str = ""
    experience: str = ""
    education: str = ""


@dataclass(frozen=True)
class SearchQuery:
    keyword: str
    city: str                  # 城市名（中文），平台城市编码由各平台 pages.py 映射
    page: int = 1
    salary_min_k: int | None = None


# Optional source diagnostics use one bounded vocabulary, never external row text.
SEARCH_SKIP_REASONS = ('invalid_job_link', 'missing_required_fields', 'keyword_mismatch', 'city_mismatch')


def search_skip_counts(source):
    """Return a sanitized page projection, or None for legacy/invalid sources.

    Sources may expose skip_reasons alongside skipped_rows after each search;
    JobSource implementations need not implement diagnostics.
    """
    counts = getattr(source, 'skip_reasons', None)
    total = getattr(source, 'skipped_rows', None)
    if (type(total) is not int or total < 0 or not isinstance(counts, dict)
            or set(counts) != set(SEARCH_SKIP_REASONS)
            or any(type(value) is not int or value < 0 for value in counts.values())
            or sum(counts.values()) != total):
        return None
    return {reason: counts[reason] for reason in SEARCH_SKIP_REASONS}


@runtime_checkable
class JobSource(Protocol):
    platform: Platform

    def search(self, space: Space, query: SearchQuery) -> list[JobListing]:
        """只读：打开搜索页，返回这一页的岗位。没有更多时返回 []。
        遇到验证码/风控/登录失效抛 browser.base.BrowserError 子类，不重试、不绕过。"""

    def detail(self, space: Space, listing: JobListing) -> str:
        """只读：打开岗位详情页，返回 JD 全文。不点「沟通」「投递」等按钮。"""


@runtime_checkable
class SearchPageCost(Protocol):
    """Optional precharged upper bound for list operations, including replay."""
    def search_page_cost(self, query: SearchQuery) -> int: ...


@runtime_checkable
class SteppedJobSource(Protocol):
    """Optional generator: yield before each additional rate-limited operation.

    StopIteration.value contains the complete page. Closing must release its tab.
    """
    def search_steps(self, space: Space, query: SearchQuery) -> Generator[None, None, list[JobListing]]: ...


class JobSourceDefaults:
    """Opt-in single-operation defaults, suitable for the offline synthetic source.

    Live multi-operation adapters must declare their own precharge and steps.
    """
    def search_page_cost(self, query: SearchQuery) -> int:
        return 1

    def search_steps(self, space: Space, query: SearchQuery) -> Generator[None, None, list[JobListing]]:
        return self.search(space, query)
        yield  # Generator contract with no additional operations.
