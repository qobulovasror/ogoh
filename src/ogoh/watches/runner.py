"""The watches job: due watches → source → rules → Telegram (WATCH_PLAN.md §3, §7).

Sources are fetched outside any session, so SQLite's write lock is never held across the network.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InputMediaPhoto, ReplyParameters
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from ogoh.bot.keyboards import key_digest, watch_item_keyboard, watch_keyboard
from ogoh.config import get_settings
from ogoh.db.models import User, Watch, WatchItem
from ogoh.db.session import session_scope
from ogoh.pipeline.match import _zone
from ogoh.watches import ai
from ogoh.watches.model import (
    SEARCH_KEYS,
    VERDICT,
    RawWatchItem,
    every_s,
    fprice,
    short,
    state_line,
    validate,
)
from ogoh.watches.rules import check_rules
from ogoh.watches.sources import SOURCES

log = logging.getLogger(__name__)

_FAILS_BEFORE_ALERT = 3
_SEND_BATCH = 20
_SEND_GAP_SECONDS = 1.0
# More matches than this in one send go out as lists, so a busy check doesn't bury the chat.
_GROUP_OVER = 3
_GROUP_CHUNK = 8
NOTIFY = ("yes", "maybe")


# --- store ---------------------------------------------------------------------


def save_watch(session: Session, cfg: dict, watch: Watch | None = None) -> Watch:
    """Validates and saves; raises ValueError. A changed search re-baselines, so old results don't flood in."""
    cfg = validate(cfg)
    clash = session.scalar(select(Watch).where(Watch.name == cfg["name"]))
    if clash is not None and clash is not watch:
        raise ValueError(f'"{cfg["name"]}" nomli watch allaqachon bor')
    now = datetime.now(UTC)
    if watch is None:
        watch = Watch(name=cfg["name"], config=cfg, created_at=now)
        session.add(watch)
    else:
        if any(watch.config.get(k) != cfg.get(k) for k in SEARCH_KEYS):
            watch.baseline_done = False
            # Unsent matches of the old search are dropped, not sent after the change.
            session.execute(
                update(WatchItem)
                .where(WatchItem.watch_id == watch.id, WatchItem.notified_at.is_(None),
                       WatchItem.verdict.in_((*NOTIFY, "pending")))
                .values(verdict="baseline", reason="qidiruv o'zgardi")
            )
        elif "ai" not in cfg:
            # AI turned off: what was waiting for it passed the rules, so it goes out.
            session.execute(
                update(WatchItem)
                .where(WatchItem.watch_id == watch.id, WatchItem.verdict == "pending")
                .values(verdict="yes")
            )
        watch.name, watch.config = cfg["name"], cfg
    watch.next_run_at = now
    session.flush()
    return watch


def vote(session: Session, watch_id: int, key_hash: str, value: int) -> WatchItem | None:
    """👍/👎 from a button. The button carries a hash, since an RSS key (a URL) won't fit in 64 bytes."""
    # ponytail: scans the watch's keys, fine for thousands; add a hash column if it ever isn't
    keys = session.scalars(select(WatchItem.key).where(WatchItem.watch_id == watch_id))
    key = next((k for k in keys if key_digest(k) == key_hash), None)
    item = session.get(WatchItem, (watch_id, key)) if key else None
    if item is not None:
        item.vote = value
    return item


def delete_watch(session: Session, watch: Watch) -> None:
    session.execute(delete(WatchItem).where(WatchItem.watch_id == watch.id))
    session.delete(watch)


def watch_rows(session: Session) -> list[tuple[Watch, int, int]]:
    """Every watch with (sent in the last 24h, seen in total)."""
    day_ago = datetime.now(UTC) - timedelta(hours=24)
    per_watch = select(WatchItem.watch_id, func.count()).group_by(WatchItem.watch_id)
    total = dict(session.execute(per_watch).all())
    day = dict(session.execute(per_watch.where(WatchItem.notified_at >= day_ago)).all())
    watches = session.scalars(select(Watch).order_by(Watch.name))
    return [(w, day.get(w.id, 0), total.get(w.id, 0)) for w in watches]


def history(
    session: Session, watch_id: int = 0, verdict: str = "", q: str = "", limit: int = 10, offset: int = 0
) -> tuple[list[WatchItem], int]:
    stmt = select(WatchItem)
    if watch_id:
        stmt = stmt.where(WatchItem.watch_id == watch_id)
    if verdict:
        stmt = stmt.where(WatchItem.verdict == verdict)
    if q:
        stmt = stmt.where(or_(WatchItem.title.contains(q, autoescape=True),
                              WatchItem.text.contains(q, autoescape=True)))
    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = session.scalars(
        stmt.order_by(WatchItem.first_seen.desc(), WatchItem.key.desc()).limit(limit).offset(offset)
    )
    return list(rows), total


# --- decision (WATCH_PLAN.md §3) -------------------------------------------------


def process(session: Session, watch: Watch, items: list[RawWatchItem], now: datetime) -> int:
    """Stores what is new (or, in change mode, changed) and returns how many.

    The first run of a "new" watch is the baseline: stored, never sent. "change" has none,
    so a ticket that is already there is reported at once.
    """
    change = watch.config.get("mode") == "change"
    known = dict(session.execute(
        select(WatchItem.key, WatchItem.state).where(WatchItem.watch_id == watch.id)
    ).all())
    baseline = not watch.baseline_done and not change
    pass_verdict = "pending" if watch.config.get("ai") else "yes"
    seen, new, fetched = [], 0, set()
    for it in items:
        state = it.state or None
        if it.key in fetched:
            continue  # the same element twice in one fetch: the first one counts
        fetched.add(it.key)
        if it.key in known and not (change and known[it.key] != state):
            seen.append(it.key)
            continue
        reason = "" if baseline else check_rules(watch.config, it)
        verdict = "baseline" if baseline else ("rule" if reason else pass_verdict)
        if it.key in known:
            # Changed: judged and sent again, with the old state kept for the message.
            row = session.get(WatchItem, (watch.id, it.key))
            row.prev_state, row.state = row.state, state
            row.title, row.text, row.url = it.title, it.text or None, it.url or None
            row.price, row.currency, row.images = it.price, it.currency, it.images
            # A change counts as a new sighting, so it sorts to the top of the history.
            row.first_seen = row.last_seen = now
            row.verdict, row.reason = verdict, reason or None
            row.model = row.prompt_hash = row.notified_at = row.vote = None
            row.ai_tries = 0
        else:
            session.add(WatchItem(
                watch_id=watch.id, key=it.key, title=it.title, text=it.text or None, url=it.url or None,
                price=it.price, currency=it.currency, images=it.images, state=state,
                first_seen=now, last_seen=now, reason=reason or None, verdict=verdict,
            ))
        new += 1
    if seen:
        session.execute(
            update(WatchItem)
            .where(WatchItem.watch_id == watch.id, WatchItem.key.in_(seen))
            .values(last_seen=now)
        )
    watch.baseline_done = True
    return new


# --- running -------------------------------------------------------------------


async def run_due(bot: Bot | None) -> None:
    """The scheduler job. Never raises: a raising job would end the watches for good."""
    try:
        now = datetime.now(UTC)
        with session_scope() as session:
            due = list(session.scalars(
                select(Watch.id)
                .where(Watch.enabled.is_(True))
                .where(or_(Watch.next_run_at.is_(None), Watch.next_run_at <= now))
                .order_by(Watch.next_run_at)
            ))
    except Exception:
        log.exception("watches: could not list due watches")
        return
    for watch_id in due:
        try:
            await run_watch(bot, watch_id)
        except Exception:
            log.exception("watch %d failed", watch_id)


# One event loop, so a set is enough: the job and a 🔍 button never check one watch at once.
_running: set[int] = set()


async def run_watch(bot: Bot | None, watch_id: int) -> None:
    if watch_id in _running:
        return
    _running.add(watch_id)
    try:
        await _run_watch(bot, watch_id)
    finally:
        _running.discard(watch_id)


async def _run_watch(bot: Bot | None, watch_id: int) -> None:
    now = datetime.now(UTC)
    with session_scope() as session:
        watch = session.get(Watch, watch_id)
        if watch is None or not watch.enabled:
            return
        name, cfg = watch.name, watch.config
        # Did the last good check of this search return anything? Old searches' items don't count.
        had_items = watch.baseline_done and session.scalar(
            select(WatchItem.key)
            .where(WatchItem.watch_id == watch_id, WatchItem.last_seen >= Watch.last_ok)
            .where(Watch.id == watch_id).limit(1)
        ) is not None
        # Set before the fetch, so a slow or broken source isn't hit again every minute.
        watch.last_run, watch.next_run_at = now, now + timedelta(seconds=every_s(cfg["every"]))

    error, items = "", []
    try:
        items = await asyncio.to_thread(SOURCES[cfg["source"]], cfg)
        if not items and had_items:
            raise RuntimeError("0 ta element qaytdi (sayt o'zgargan bo'lishi mumkin)")
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"[:300]

    with session_scope() as session:
        watch = session.get(Watch, watch_id)
        if watch is None:
            return
        was_alerted, fails = watch.alerted, watch.fail_count
        if error:
            watch.fail_count, watch.last_error = fails + 1, error
        else:
            # Edited mid-fetch: these items belong to the old search; the next tick uses the new one.
            if watch.config == cfg:
                process(session, watch, items, now)
            watch.last_ok, watch.fail_count, watch.alerted, watch.last_error = now, 0, False, None

    if error:
        log.warning("watch %s: %s", name, error)
        if fails + 1 >= _FAILS_BEFORE_ALERT and not was_alerted:
            if await alert(bot, f"⚠️ {name}: manba ishlamayapti ({fails + 1} marta)\n{error}"):
                with session_scope() as session:
                    session.execute(update(Watch).where(Watch.id == watch_id).values(alerted=True))
    elif was_alerted:
        await alert(bot, f"✅ {name}: manba tiklandi ({fails} marta xato bo'lgan edi)")

    await judge_pending(watch_id)
    await send_pending(bot, watch_id)


_AI_BATCHES_PER_RUN = 5


async def judge_pending(watch_id: int) -> None:
    """Rule-passed elements through the watch's AI chain, a batch at a time (WATCH_PLAN.md §8).

    A failed batch waits for the next check; after MAX_TRIES it is sent as ❓ without AI, so a match is never lost.
    """
    for _ in range(_AI_BATCHES_PER_RUN):
        with session_scope() as session:
            watch = session.get(Watch, watch_id)
            if watch is None or not (cfg := watch.config.get("ai")):
                return
            rows = list(session.scalars(
                select(WatchItem)
                .where(WatchItem.watch_id == watch_id, WatchItem.verdict == "pending")
                .order_by(WatchItem.first_seen, WatchItem.key)
                .limit(ai.BATCH)
            ))
            if not rows:
                return
            if ai.calls_today(session) >= get_settings().watch_ai_daily_limit:
                log.warning("watch %s: daily AI limit reached, %d+ waiting", watch.name, len(rows))
                return
            prompt = ai.with_votes(session, watch_id, cfg["prompt"])

        llm, verdicts, error = None, {}, ""
        try:
            llm = ai.chain(cfg.get("models"))
            verdicts = await asyncio.to_thread(ai.judge, llm, prompt, rows)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:200]
            log.warning("watch %d: AI failed (%s)", watch_id, error)

        with session_scope() as session:
            if llm is not None:
                ai.count_call(session, llm.model, ok=not error)
            for i, r in enumerate(rows):
                item = session.get(WatchItem, (watch_id, r.key))
                if item is None or item.verdict != "pending":
                    continue
                if v := verdicts.get(i):
                    item.verdict, item.reason, item.model = v.verdict, v.reason or None, llm.model
                    item.prompt_hash = ai.prompt_hash(cfg["prompt"])
                    continue
                item.ai_tries += 1
                if item.ai_tries >= ai.MAX_TRIES:
                    item.verdict = "maybe"
                    item.reason = f"⚠️ AI javob bermadi: {error or 'javobda yo‘q'}"
        if error:
            return


# --- Telegram ------------------------------------------------------------------


def is_quiet(now: datetime | None = None) -> bool:
    """Inside WATCH_QUIET_HOURS, in the admin's time zone: messages then go out without sound."""
    settings = get_settings()
    if not settings.watch_quiet_hours:
        return False
    start, end = map(int, settings.watch_quiet_hours.split("-"))
    with session_scope() as session:
        tz = session.scalar(select(User.timezone).where(User.telegram_id == settings.admin_telegram_id))
    hour = (now or datetime.now(UTC)).astimezone(_zone(tz or "Asia/Tashkent")).hour
    return start <= hour < end if start <= end else (hour >= start or hour < end)


def link(title: str, url: str | None) -> str:
    if (url or "").startswith(("http://", "https://")):
        return f'<a href="{escape(url)}">{escape(title)}</a>'
    return escape(title)


def item_line(r: WatchItem, tail: str = "") -> str:
    """One element in a list (a grouped message, /history): verdict, linked title, price, state, reason."""
    line = (f"{VERDICT.get(r.verdict, '')} {link(short(r.title, 80), r.url)} "
            f"{escape(fprice(r.price, r.currency))}{tail}")
    if state := state_line(r.prev_state, r.state):
        line += f"\n    {escape(short(state, 150))}"
    if r.reason:
        line += f"\n    💬 {escape(short(r.reason, 150))}"
    return line


def item_text(watch: Watch, r: WatchItem) -> str:
    icon = escape(watch.config.get("icon", "🔔"))
    price = fprice(r.price, r.currency)
    lines = [
        f"{icon} <b>{escape(watch.name)}</b> {VERDICT.get(r.verdict, '')}".strip(),
        f"<b>{escape(r.title or '')}{' — ' + escape(price) if price else ''}</b>",
    ]
    if r.text:
        lines.append(escape(short(r.text, 300)))
    if state := state_line(r.prev_state, r.state):
        lines.append(escape(state))
    if r.reason:
        lines.append("💬 " + escape(r.reason))
    if r.url:
        lines.append("🔗 " + escape(r.url))
    return "\n".join(lines)


async def send_item(bot: Bot, chat_id: int, watch: Watch, r: WatchItem, quiet: bool = False) -> None:
    msg = await bot.send_message(
        chat_id,
        item_text(watch, r),
        reply_markup=watch_item_keyboard(watch.id, r.key),
        link_preview_options={"is_disabled": True},
        disable_notification=quiet,
    )
    images = (r.images or [])[:10]
    if not images:
        return
    reply = ReplyParameters(message_id=msg.message_id)
    try:
        if len(images) == 1:
            await bot.send_photo(chat_id, images[0], reply_parameters=reply, disable_notification=True)
        else:
            await bot.send_media_group(
                chat_id, [InputMediaPhoto(media=u) for u in images],
                reply_parameters=reply, disable_notification=True,
            )
    except Exception as exc:
        # The text already landed; a dead image link must not make it send twice.
        log.warning("watch %s: images not sent for %s (%s)", watch.name, r.key, exc)


async def send_pending(bot: Bot | None, watch_id: int) -> int:
    """Matching but unsent elements. If Telegram is down they wait for the next check."""
    admin = get_settings().admin_telegram_id
    if bot is None or not admin:
        return 0
    with session_scope() as session:
        watch = session.get(Watch, watch_id)
        rows = list(session.scalars(
            select(WatchItem)
            .where(WatchItem.watch_id == watch_id)
            .where(WatchItem.verdict.in_(NOTIFY), WatchItem.notified_at.is_(None))
            .order_by(WatchItem.first_seen, WatchItem.key)
            .limit(_SEND_BATCH)
        ))
    if watch is None or not rows:
        return 0

    quiet, grouped = is_quiet(), len(rows) > _GROUP_OVER
    batches = ([rows[i:i + _GROUP_CHUNK] for i in range(0, len(rows), _GROUP_CHUNK)] if grouped
               else [[r] for r in rows])
    sent = 0
    for batch in batches:
        try:
            if grouped:
                head = f"{escape(watch.config.get('icon', '🔔'))} <b>{escape(watch.name)}</b>: {len(batch)} ta"
                await bot.send_message(
                    admin, "\n".join([head, *map(item_line, batch)]),
                    reply_markup=watch_keyboard(watch.id, True),
                    link_preview_options={"is_disabled": True}, disable_notification=quiet,
                )
            else:
                await send_item(bot, admin, watch, batch[0], quiet)
        except TelegramBadRequest as exc:
            # Rejected for good (the content, not the network): marked so it can't block the rest.
            log.warning("watch %s: %s rejected by Telegram (%s)", watch.name, batch[0].key, exc)
        except Exception:
            log.exception("watch %s: send failed, retrying next check", watch.name)
            break
        with session_scope() as session:
            session.execute(
                update(WatchItem)
                .where(WatchItem.watch_id == watch_id, WatchItem.key.in_([r.key for r in batch]))
                .values(notified_at=datetime.now(UTC))
            )
        sent += len(batch)
        await asyncio.sleep(_SEND_GAP_SECONDS)
    return sent


async def alert(bot: Bot | None, text: str) -> bool:
    admin = get_settings().admin_telegram_id
    if bot is None or not admin:
        return False
    try:
        await bot.send_message(admin, escape(text), disable_notification=is_quiet())
        return True
    except Exception as exc:
        log.warning("watch alert not sent: %s", exc)
        return False
