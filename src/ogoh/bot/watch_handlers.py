"""Watch commands and buttons — admin only (WATCH_PLAN.md §5).

The router filter drops everyone else's updates, so a subscriber gets no reply and no hint.
"""

import asyncio
from datetime import UTC, datetime
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.orm import Session

from ogoh.bot.handlers import _ago
from ogoh.bot.keyboards import (
    WATCH_PREFIX,
    watch_history_keyboard,
    watch_keyboard,
    watch_pick_keyboard,
)
from ogoh.config import get_settings
from ogoh.db.models import Watch
from ogoh.db.session import session_scope
from ogoh.watches import ai
from ogoh.watches.model import VERDICT, fprice, short, state_line
from ogoh.watches.runner import history, run_watch, vote, watch_rows

watch_router = Router()

_PAGE = 10


def is_admin(obj) -> bool:
    admin = get_settings().admin_telegram_id
    return bool(admin) and obj.from_user is not None and obj.from_user.id == admin


watch_router.message.filter(is_admin)
watch_router.callback_query.filter(is_admin)


def link(title: str, url: str | None) -> str:
    if (url or "").startswith(("http://", "https://")):
        return f'<a href="{escape(url)}">{escape(title)}</a>'
    return escape(title)


def watch_line(w: Watch, day: int, total: int) -> str:
    err = f"\n⚠️ {escape(short(w.last_error, 200))}" if w.fail_count else ""
    return (
        f"{'▶️' if w.enabled else '⏸'} <b>{escape(w.name)}</b> · {escape(w.config['source'])}"
        f" · har {escape(w.config['every'])}\n"
        f"oxirgi: {_ago(w.last_run, datetime.now(UTC))} · 24s: {day} · jami: {total}{err}"
    )


def history_view(session: Session, w: Watch, offset: int):
    rows, total = history(session, w.id, limit=_PAGE, offset=offset)
    if not rows:
        return f"📜 <b>{escape(w.name)}</b>: hali hech narsa yo'q.", None
    now = datetime.now(UTC)
    lines = [f"📜 <b>{escape(w.name)}</b> ({offset + 1}–{offset + len(rows)} / {total})"]
    for r in rows:
        line = (f"{VERDICT.get(r.verdict, '')} {link(short(r.title, 80), r.url)} "
                f"{escape(fprice(r.price, r.currency))} · {_ago(r.first_seen, now)}")
        if state := state_line(r.prev_state, r.state):
            line += f"\n    {escape(short(state, 150))}"
        if r.reason:
            line += f"\n    💬 {escape(short(r.reason, 150))}"
        lines.append(line)
    more = offset + _PAGE < total
    return "\n".join(lines), watch_history_keyboard(w.id, offset + _PAGE) if more else None


@watch_router.message(Command("watches"))
async def handle_watches(message: Message) -> None:
    with session_scope() as session:
        rows = [(w.id, w.enabled, watch_line(w, day, total)) for w, day, total in watch_rows(session)]
    if not rows:
        await message.answer("Hali watch yo'q. Admin panelda qo'shing (Watch'lar sahifasi).")
        return
    for watch_id, enabled, text in rows:
        await message.answer(text, reply_markup=watch_keyboard(watch_id, enabled))


@watch_router.message(Command("history"))
async def handle_history(message: Message, command: CommandObject) -> None:
    name = (command.args or "").strip()
    with session_scope() as session:
        w = session.scalar(select(Watch).where(Watch.name == name)) if name else None
        if w is not None:
            text, keyboard = history_view(session, w, 0)
        else:
            picks = list(session.execute(select(Watch.id, Watch.name).order_by(Watch.name)).all())
            text = "Qaysi watch?" if picks else "Hali watch yo'q."
            keyboard = watch_pick_keyboard(picks) if picks else None
    await message.answer(text, reply_markup=keyboard)


@watch_router.message(Command("wtest"))
async def handle_wtest(message: Message, command: CommandObject) -> None:
    """/wtest <watch> [model ...]: the latest elements judged by each model, side by side."""
    name, *models = (command.args or "").split()
    with session_scope() as session:
        w = session.scalar(select(Watch).where(Watch.name == name)) if name else None
        cfg = w.config if w else {}
        rows = ai.sample(session, w.id) if w else []
    if not (cfg.get("ai") and rows):
        await message.answer("Ishlatish: /wtest &lt;watch&gt; [model ...] — watch'da ai.prompt va elementlar bo'lsin.")
        return
    models = models or cfg["ai"].get("models") or ai.default_models()
    await message.answer(f"⏳ {len(rows)} ta element, {len(models)} ta model…")
    results = await asyncio.to_thread(ai.compare, cfg["ai"]["prompt"], rows, models)
    await message.answer(f"<pre>{escape(ai.compare_text(rows, results)[:3900])}</pre>")


@watch_router.callback_query(F.data.startswith(f"{WATCH_PREFIX}:"))
async def handle_watch_button(callback: CallbackQuery, bot: Bot | None = None) -> None:
    parts = (callback.data or "").split(":")
    try:
        act, watch_id = parts[1], int(parts[2])
        arg = parts[3] if len(parts) > 3 else ""
        offset = max(0, int(arg)) if act == "h" and arg else 0
    except (IndexError, ValueError):
        await callback.answer()
        return

    note, reply, run_now = None, None, False
    with session_scope() as session:
        w = session.get(Watch, watch_id)
        if w is None:
            note = "watch topilmadi"
        elif act in ("u", "d"):
            item = vote(session, watch_id, arg, 1 if act == "u" else -1)
            note = "topilmadi" if item is None else ("👍" if act == "u" else "👎") + " saqlandi"
        elif act in ("p", "r"):
            w.enabled = run_now = act == "r"
            if w.enabled:
                w.next_run_at = datetime.now(UTC)
            note = "▶️ yoqildi" if w.enabled else "⏸ to'xtatildi"
        elif act == "c":
            run_now = w.enabled
            note = "🔍 tekshirilmoqda" if w.enabled else "⏸ avval yoqing"
        elif act == "h":
            reply = history_view(session, w, offset)

    if reply and isinstance(callback.message, Message):
        await callback.message.answer(reply[0], reply_markup=reply[1])
    await callback.answer(note)
    if run_now:
        # Same process as the job, so no waiting for the next minute (as in Tracker).
        await run_watch(bot, watch_id)
