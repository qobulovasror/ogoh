"""The recurring job: refresh the news, then hand each person what they are owed."""

import asyncio
import fcntl
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import make_url, select

from ogoh.bot.keyboards import feedback_keyboard
from ogoh.config import get_settings
from ogoh.db.models import Delivery, User
from ogoh.db.session import session_scope
from ogoh.llm.base import LLMProvider
from ogoh.llm.fallback import FallbackProvider
from ogoh.llm.gemini import GeminiProvider
from ogoh.llm.groq import GroqProvider
from ogoh.llm.rotating import RotatingProvider, split_keys
from ogoh.pipeline.dedupe import assign_clusters
from ogoh.pipeline.digest import render_telegram_messages
from ogoh.pipeline.enrich import enrich_pending
from ogoh.pipeline.extract import extract_pending
from ogoh.pipeline.ingest import ingest_all
from ogoh.pipeline.match import is_due, pending_for_user
from ogoh.pipeline.research import research_top_stories
from ogoh.pipeline.retention import prune_agent_data, prune_raw_text

log = logging.getLogger(__name__)

# Telegram allows about 30 messages a second across a bot. Nowhere near binding at
# this size, but a fleet of fifty sends in a tight loop is exactly the shape that
# earns a 429, and honouring a small gap costs nothing.
_SEND_GAP_SECONDS = 0.05


@dataclass(slots=True)
class PipelineStats:
    new_items: int = 0
    stories: int = 0
    extracted: int = 0
    enriched: int = 0
    skipped: int = 0  # items whose LLM batch failed
    researched: int = 0
    pruned: int = 0
    busy: bool = False  # another process was already running it


def _build_provider(settings) -> LLMProvider | None:
    """Gemini first, Groq behind it — whichever keys are set.

    GEMINI_API_KEY may be several keys, comma-separated: they are rotated for
    load-spread and failover. Then Groq sits behind the whole Gemini rotation as
    a different-provider fallback. One key: that provider alone. No key: None, and
    the caller skips every LLM step and says so.
    """
    providers: list[LLMProvider] = []
    gemini_keys = split_keys(settings.gemini_api_key)
    if gemini_keys:
        gemini = [GeminiProvider(api_key=key, model=settings.gemini_model) for key in gemini_keys]
        providers.append(gemini[0] if len(gemini) == 1 else RotatingProvider(gemini))
    if settings.groq_api_key:
        providers.append(GroqProvider(api_key=settings.groq_api_key, model=settings.groq_model))

    if not providers:
        return None
    if len(providers) == 1:
        return providers[0]
    return FallbackProvider(providers)


def _lock_path(database_url: str) -> Path | None:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or url.database in (None, "", ":memory:"):
        return None
    return Path(f"{url.database}.pipeline.lock")


@contextmanager
def _exclusive(path: Path | None) -> Iterator[bool]:
    """True if this process got the lock; the OS frees it if the process dies."""
    if path is None:
        yield True
        return
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            got = True
        except BlockingIOError:
            got = False
        yield got


def run_pipeline(*, enrich_limit: int | None = None, skip_llm: bool = False) -> PipelineStats:
    """One run at a time across processes: the bot's tick, the panel's button, the CLI."""
    with _exclusive(_lock_path(get_settings().database_url)) as mine:
        if not mine:
            log.warning("pipeline already running in another process — skipped")
            return PipelineStats(busy=True)
        return _run_pipeline(enrich_limit=enrich_limit, skip_llm=skip_llm)


def _run_pipeline(*, enrich_limit: int | None, skip_llm: bool) -> PipelineStats:
    """Refresh: ingest, cluster, enrich. Blocking — call it off the event loop.

    The one definition of the sequence. The bot's tick and the one-shot CLI both
    come through here so the two cannot drift apart.
    """
    settings = get_settings()
    stats = PipelineStats()

    provider = None if skip_llm else _build_provider(settings)

    # Committed after every stage, and per batch inside the LLM stages: SQLite
    # keeps one writer, and a transaction held open across feeds and model calls
    # turned every bot and panel write in that window into "database is locked".
    with session_scope() as session:
        ingested = ingest_all(session)
        session.commit()
        stats.new_items = ingested.new
        log.info("ingest: %d new, %d already seen", ingested.new, ingested.duplicate)
        if ingested.failed_sources:
            log.error("sources that failed: %s", ", ".join(ingested.failed_sources))
        if ingested.empty_sources:
            log.warning("sources that returned nothing: %s", ", ".join(ingested.empty_sources))

        deduped = assign_clusters(session, provider)
        session.commit()
        stats.stories = deduped.clustered
        log.info(
            "dedupe: %d stories, %d folded in (%d judged, %d of those merged)",
            deduped.clustered,
            deduped.merged + deduped.merged_by_model,
            deduped.adjudicated,
            deduped.merged_by_model,
        )

        extracted = extract_pending(session)
        session.commit()
        stats.extracted = extracted.improved
        if extracted.attempted:
            log.info(
                "extract: %d fetched, %d improved, %d unavailable",
                extracted.attempted,
                extracted.improved,
                extracted.failed,
            )

        # Runs regardless of the LLM: it drops old text, not anything the model
        # produces, so it must not be stranded behind the no-provider early return.
        stats.pruned = prune_raw_text(session, settings.raw_text_retention_days)
        prune_agent_data(
            session, settings.agent_message_retention_days, settings.agent_cache_ttl_hours
        )
        session.commit()

        if provider is None:
            if not skip_llm:
                log.error("no LLM key set (GEMINI_API_KEY / GROQ_API_KEY) — skipping enrichment")
            return stats

        enriched = enrich_pending(
            session, provider, batch_size=settings.enrich_batch_size, limit=enrich_limit
        )
        stats.enriched = enriched.enriched
        stats.skipped = enriched.skipped
        log.info(
            "enrich: %d items over %d calls, %d skipped",
            enriched.enriched,
            enriched.batches,
            enriched.skipped,
        )

        # Gated by the cluster already having a write-up rather than by a clock:
        # the day's biggest story gets its deep dive when it lands, not at some
        # hour that may be before it happened.
        researched = research_top_stories(session, provider, limit=settings.research_per_run)
        stats.researched = researched.written
        if researched.written:
            log.info("research: wrote up %d stories", researched.written)

    return stats


async def deliver_due_digests(bot: Bot) -> int:
    now = datetime.now(UTC)
    limit = get_settings().digest_limit
    sent = 0

    with session_scope() as session:
        users = session.scalars(select(User).where(User.is_active.is_(True))).all()

        for user in users:
            if not is_due(user, now):
                continue

            entries = pending_for_user(session, user, limit=limit)
            if not entries:
                continue

            delivered = await _send(bot, session, user, entries)
            if delivered:
                # Recorded only once the send has landed. The other order drops a
                # digest on the floor every time Telegram hiccups; this one at worst
                # repeats one, and a repeat is the cheaper mistake.
                for entry in entries:
                    session.add(
                        Delivery(
                            user_id=user.id,
                            cluster_id=entry.item.cluster_id or entry.item.id,
                            sent_at=now,
                        )
                    )
                user.last_digest_at = now
                sent += 1
            # Per person, so no write stays open across the next send's network wait.
            session.commit()
            if delivered:
                await asyncio.sleep(_SEND_GAP_SECONDS)

    return sent


async def _send(bot: Bot, session, user: User, entries: list) -> bool:
    messages = render_telegram_messages(entries, lang=user.lang)
    try:
        for position, text in enumerate(messages, start=1):
            await bot.send_message(
                user.telegram_id,
                text,
                # The numbered vote buttons go under the last part, after every story.
                reply_markup=feedback_keyboard(entries) if position == len(messages) else None,
                link_preview_options={"is_disabled": True},
            )
        return True
    except TelegramForbiddenError:
        # They blocked the bot or deleted the chat. Telegram will reject every
        # future send too, so stop trying rather than logging this forever.
        log.info("user %d blocked the bot — deactivating", user.telegram_id)
        user.is_active = False
        return False
    except TelegramRetryAfter as exc:
        log.warning("rate limited, retry after %ss — leaving user %d for the next run",
                    exc.retry_after, user.telegram_id)
        return False
    except Exception:
        log.exception("failed to send digest to user %d", user.telegram_id)
        return False
