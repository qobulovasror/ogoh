"""Bot process: command handling plus the recurring pipeline job.

One process rather than two. At tens of users the pipeline is a few seconds of
work every twenty minutes, and a second process would buy isolation nobody needs
yet at the cost of a queue and a deployment.
"""

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import BaseStorage
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeChat
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from ogoh import logsetup
from ogoh.bot.agent_handlers import agent_router
from ogoh.bot.handlers import router
from ogoh.bot.watch_handlers import watch_router
from ogoh.config import Settings, get_settings
from ogoh.db.session import init_db
from ogoh.watches.runner import run_due
from ogoh.worker import deliver_due_digests, run_pipeline

log = logging.getLogger("ogoh.bot")

_INTERVAL_MINUTES = 20

# Telegram's "/" menu (as Tracker set it). Admin commands show only in the admin's chat.
_COMMANDS = [
    ("topics", "mavzu tanlash"),
    ("keywords", "erkin kalit so'zlar"),
    ("freq", "darhol / kunlik / haftalik / o'chirilgan"),
    ("time", "kunlik yig'ma soati"),
    ("zone", "vaqt mintaqasi"),
    ("level", "muhimlik chegarasi"),
    ("lang", "xulosalar tili"),
    ("settings", "hamma sozlama bir ekranda"),
    ("preview", "hozir nima borligini ko'rish"),
    ("sources", "manba sog'ligi"),
    ("stats", "umumiy holat"),
    ("pause", "vaqtincha to'xtatish"),
    ("stop", "obunani bekor qilish"),
    ("ask", "qidiruv agenti bilan suhbat"),
]
_ADMIN_COMMANDS = [
    ("watches", "watch'lar va tugmalar"),
    ("history", "watch topganlari va rad etilganlari"),
    ("wtest", "modellarni solishtirish"),
    ("admin", "admin panelga kirish kodi"),
]


async def set_commands(bot: Bot, admin_id: int) -> None:
    """Never raises: a missing menu must not keep the bot from starting."""
    def menu(pairs):
        return [BotCommand(command=c, description=d) for c, d in pairs]

    try:
        await bot.set_my_commands(menu(_COMMANDS))
        if admin_id:
            await bot.set_my_commands(
                menu(_COMMANDS + _ADMIN_COMMANDS), scope=BotCommandScopeChat(chat_id=admin_id)
            )
    except Exception:
        log.warning("bot command menu not set", exc_info=True)


def build_storage(settings: Settings) -> BaseStorage:
    """Redis when configured and importable, memory otherwise.

    Opt-in and defensive: a missing redis package or an unreachable URL falls
    back to memory with a logged error rather than refusing to start the bot.
    """
    if not settings.redis_url:
        return MemoryStorage()
    try:
        from aiogram.fsm.storage.redis import RedisStorage

        storage = RedisStorage.from_url(settings.redis_url)
        log.info("FSM storage: Redis")
        return storage
    except Exception:
        log.exception("Redis FSM storage unavailable — falling back to memory")
        return MemoryStorage()


async def _tick(bot: Bot) -> None:
    # Two try blocks, not one: collecting news and handing it over are separate
    # concerns, and sharing a failure meant that a bad feed or an exhausted LLM
    # quota also withheld the stories already sitting enriched in the database.
    # Readers got silence at nine in the morning over something that had nothing
    # to do with them.
    #
    # Swallowing at all, in both: a raising job gets dropped by APScheduler, so
    # letting one through would end the bot's news for good.
    try:
        await asyncio.to_thread(run_pipeline)
    except Exception:
        log.exception("pipeline failed")

    try:
        sent = await deliver_due_digests(bot)
        if sent:
            log.info("delivered %d digests", sent)
    except Exception:
        log.exception("delivery failed")


async def _run() -> int:
    settings = get_settings()
    if not settings.telegram_bot_token:
        log.error("TELEGRAM_BOT_TOKEN is not set — get one from @BotFather")
        return 1

    init_db()

    bot = Bot(
        settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    await set_commands(bot, settings.admin_telegram_id)
    # Memory by default, Redis if REDIS_URL is set — the latter keeps an open
    # /ask conversation alive across a restart. Either way a dropped one is
    # recoverable by asking again.
    dispatcher = Dispatcher(storage=build_storage(settings))
    dispatcher.include_router(router)
    dispatcher.include_router(agent_router)
    dispatcher.include_router(watch_router)

    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        _tick,
        "interval",
        minutes=_INTERVAL_MINUTES,
        args=[bot],
        id="pipeline",
        # A tick that outruns the interval must not start a second copy of
        # itself, and a tick missed while the process was down should run once,
        # not once per interval that elapsed.
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )
    # Its own job, so a stuck feed or LLM in the pipeline never delays a watch, and back.
    scheduler.add_job(
        run_due,
        "interval",
        seconds=60,
        args=[bot],
        id="watches",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
    )
    scheduler.start()
    log.info("scheduler started — pipeline every %d minutes, watches every minute", _INTERVAL_MINUTES)

    try:
        await dispatcher.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await bot.session.close()
    return 0


def run() -> int:
    logsetup.configure()
    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(run())
