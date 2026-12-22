"""FSM storage selection: memory by default, safe fallback when Redis can't load."""

from aiogram.fsm.storage.memory import MemoryStorage

from ogoh.bot.main import build_storage, set_commands
from ogoh.config import Settings


def test_no_redis_url_uses_memory():
    assert isinstance(build_storage(Settings(redis_url="")), MemoryStorage)


def test_an_unusable_redis_url_falls_back_to_memory_without_raising():
    # The redis package is not installed here, so importing RedisStorage fails —
    # the bot must still come up on memory rather than crash on startup.
    storage = build_storage(Settings(redis_url="redis://localhost:6379/0"))
    assert isinstance(storage, MemoryStorage)


class MenuBot:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    async def set_my_commands(self, commands, scope=None):
        if self.fail:
            raise RuntimeError("no network")
        self.calls.append(([c.command for c in commands], scope))


async def test_watch_commands_are_in_the_admin_menu_only():
    bot = MenuBot()
    await set_commands(bot, 42)
    (everyone, default), (admin, scope) = bot.calls
    assert default is None and "watches" not in everyone
    assert scope.chat_id == 42 and {"watches", "history", "wtest", "admin"} <= set(admin)

    await set_commands(MenuBot(fail=True), 42)  # logged, not raised
