"""Schema: sources, items, enrichment, users, subscriptions, deliveries.

Tags and entities are JSON rather than a Postgres ARRAY so the same models run on
SQLite now and on Postgres later without a rewrite. JSON maps to JSONB on
Postgres, which indexes fine, so this is not a decision that has to be undone.
"""

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    kind: Mapped[str] = mapped_column(String(32))
    url: Mapped[str] = mapped_column(String(512))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    # 1 = primary (the lab itself), 2 = strong secondary, 3 = general press.
    # Used to pick the canonical item once clustering lands in P2.
    trust_tier: Mapped[int] = mapped_column(SmallInteger, default=2)

    last_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    items: Mapped[list["Item"]] = relationship(back_populates="source")


class Item(Base):
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"), index=True)

    url: Mapped[str] = mapped_column(String(1024))
    canonical_url: Mapped[str] = mapped_column(String(1024))
    url_hash: Mapped[str] = mapped_column(String(64), unique=True)

    title: Mapped[str] = mapped_column(String(512))
    author: Mapped[str | None] = mapped_column(String(256))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw_text: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # The id of this story's canonical item — its earliest publisher. An item
    # that nobody else ran points at itself. NULL means dedupe hasn't seen it yet.
    cluster_id: Mapped[int | None] = mapped_column(index=True)

    # The source asserts raw_text is already the whole item, so extraction must
    # leave it alone. The changelog parser is the one that knows: it cut the
    # section out itself, and fetching its URL would return the entire release
    # notes page and overwrite one correct entry with all of them.
    #
    # server_default, not just default: SQLAlchemy's `default` is applied by the
    # ORM on insert and emits no DDL, so adding this NOT NULL column to a table
    # that already holds rows leaves SQLite with nothing to put in them —
    # "Cannot add a NOT NULL column with default value NULL".
    text_complete: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    # When extraction last tried, whether or not it worked. Without it a paywall
    # or a 403 gets refetched every twenty minutes for as long as the bot lives.
    text_extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    source: Mapped[Source] = relationship(back_populates="items")
    enrichment: Mapped["ItemEnrichment | None"] = relationship(
        back_populates="item", uselist=False
    )

    __table_args__ = (Index("ix_items_published_at", "published_at"),)


class ItemEnrichment(Base):
    __tablename__ = "item_enrichment"

    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"), primary_key=True)

    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    entities: Mapped[list[str]] = mapped_column(JSON, default=list)
    importance: Mapped[int] = mapped_column(SmallInteger, index=True)
    summary: Mapped[str] = mapped_column(Text)

    # Written in the same call as the English one, so it costs no extra quota.
    # Nullable because rows enriched before this existed have none, and the
    # renderer falls back rather than showing a subscriber an empty digest.
    summary_uz: Mapped[str | None] = mapped_column(Text)

    model_used: Mapped[str] = mapped_column(String(64))
    enriched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    item: Mapped[Item] = relationship(back_populates="enrichment")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)

    # Telegram ids exceed 2^31, so this must be BigInteger — the default Integer
    # holds today's ids and silently overflows on newer accounts.
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[str | None] = mapped_column(String(64))

    lang: Mapped[str] = mapped_column(String(8), default="uz")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Tashkent")

    digest_mode: Mapped[str] = mapped_column(String(16), default="daily")  # see DIGEST_MODES
    digest_hour: Mapped[int] = mapped_column(SmallInteger, default=9)
    min_importance: Mapped[int] = mapped_column(SmallInteger, default=6)

    # Without this a 20-minute scheduler would re-send a daily digest every 20
    # minutes for the whole hour it is due — the deliveries ledger would keep the
    # stories from repeating, but the reader still gets three empty-ish messages.
    last_digest_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # Gate for the interactive /ask agent. Off by default; an admin turns it on
    # per person, because general web Q&A on a shared quota is not something to
    # open to everyone. server_default, like text_complete, so the NOT NULL
    # column applies to a users table that already holds rows.
    agent_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )

    topics: Mapped[list["UserTopic"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )
    keywords: Mapped[list["UserKeyword"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )


class UserTopic(Base):
    __tablename__ = "user_topics"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    tag: Mapped[str] = mapped_column(String(32), primary_key=True)

    user: Mapped[User] = relationship(back_populates="topics")


class UserKeyword(Base):
    """A free-text interest, matched against an item's title and entities.

    The taxonomy in user_topics is a closed set of ten; this is the escape hatch
    for the reader who wants "MCP" or "Anthropic" specifically. Stored lowercased
    so the match is a plain case-insensitive containment, no per-query folding.
    """

    __tablename__ = "user_keywords"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    keyword: Mapped[str] = mapped_column(String(32), primary_key=True)

    user: Mapped[User] = relationship(back_populates="keywords")


class Delivery(Base):
    """The idempotency ledger.

    PRIMARY KEY(user_id, cluster_id) is what actually makes it impossible to send
    one person the same story twice. Every guard above this is a convenience; this
    is the one that holds when the process dies mid-run or two instances race.
    Keyed on cluster, not item, so a story republished by a second outlet does not
    come round again.
    """

    __tablename__ = "deliveries"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    cluster_id: Mapped[int] = mapped_column(primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ClusterResearch(Base):
    """The deep dive on one story.

    Keyed by cluster, written once. Nothing here re-reads a story we have already
    written up: the run costs a call and the news has not changed since morning.
    """

    __tablename__ = "cluster_research"

    cluster_id: Mapped[int] = mapped_column(primary_key=True)
    body: Mapped[str] = mapped_column(Text)
    body_uz: Mapped[str | None] = mapped_column(Text)
    model_used: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentUsage(Base):
    """One row per user per day: how many agent questions they have spent.

    The per-day budget lives here rather than in memory so it survives a restart
    and is shared across processes. Keyed on (user, day) so yesterday's count
    never bleeds into today's — a new day is simply a row that does not exist yet.
    """

    __tablename__ = "agent_usage"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)


class AgentQueryCache(Base):
    """A recent agent answer, keyed by a hash of the question.

    General web Q&A means the same question gets asked more than once, and each
    miss is a paid search plus an LLM call. A short TTL (checked in code, not the
    schema) turns a repeat into a free lookup.
    """

    __tablename__ = "agent_query_cache"

    query_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentMessage(Base):
    """A flat transcript of agent exchanges, for the admin to review.

    One row per message — the user's question and the agent's answer (or its
    clarifying question). Tool steps are not logged; the point is what the person
    asked and what they got back, not the internal reasoning. Content is capped on
    write so a long answer can't bloat the row.
    """

    __tablename__ = "agent_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # "user" | "assistant"
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AdminLoginCode(Base):
    """A one-time code that logs the admin into the web panel.

    The bot process issues it (only to the configured admin id) and the admin
    process verifies it — two processes, so the handoff has to go through the
    shared database rather than memory. Short-lived and single-use: verifying a
    code deletes it, and an expired one is refused.
    """

    __tablename__ = "admin_login_codes"

    code: Mapped[str] = mapped_column(String(12), primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Feedback(Base):
    """What a reader thought of a story.

    Collected now, acted on later. With a handful of subscribers the votes are far
    too sparse to tune anything against, and inventing a scoring rule for data
    that does not exist yet would be guessing. But votes cannot be collected
    retroactively, so the recording starts today and the rule waits for something
    to calibrate against.

    Keyed per story, not per item, so a vote survives a rerun being folded in.
    """

    __tablename__ = "feedback"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    cluster_id: Mapped[int] = mapped_column(primary_key=True)
    vote: Mapped[int] = mapped_column(SmallInteger)  # +1 or -1
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Watch(Base):
    """An admin-defined monitor: a source plus rules (WATCH_PLAN.md §3).

    The config is the validated TOML as JSON; the columns are the run state.
    """

    __tablename__ = "watches"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)
    config: Mapped[dict] = mapped_column(JSON)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # NULL or past = due on the next tick; the panel's "check now" writes now().
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    alerted: Mapped[bool] = mapped_column(Boolean, default=False)
    baseline_done: Mapped[bool] = mapped_column(Boolean, default=False)
    last_error: Mapped[str | None] = mapped_column(Text)


class WatchItem(Base):
    """One element a watch has seen. notified_at NULL with a yes/maybe verdict = still to send."""

    __tablename__ = "watch_items"

    watch_id: Mapped[int] = mapped_column(ForeignKey("watches.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(256), primary_key=True)

    title: Mapped[str] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(String(1024))
    price: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(8))
    images: Mapped[list[str]] = mapped_column(JSON, default=list)
    state: Mapped[str | None] = mapped_column(Text)
    prev_state: Mapped[str | None] = mapped_column(Text)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    verdict: Mapped[str] = mapped_column(String(16))  # baseline|rule|yes|maybe|no|pending
    reason: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(64))
    prompt_hash: Mapped[str | None] = mapped_column(String(64))
    ai_tries: Mapped[int] = mapped_column(Integer, default=0)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    vote: Mapped[int | None] = mapped_column(SmallInteger)  # +1 / -1


class WatchAIUsage(Base):
    """AI calls per day and model, for WATCH_AI_DAILY_LIMIT. A new day is a row that does not exist yet."""

    __tablename__ = "watch_ai_usage"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    model: Mapped[str] = mapped_column(String(64), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
