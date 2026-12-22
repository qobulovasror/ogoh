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


async def test_each_chat_gets_only_the_commands_it_can_use():
    bot = MenuBot()
    await set_commands(bot, 42, [(7, True), (8, False)])
    (everyone, default), *scoped = bot.calls
    menus = {scope.chat_id: set(commands) for commands, scope in scoped}

    assert default is None
    assert set(everyone) == {"topics", "freq", "time", "settings", "preview", "stop"}
    assert menus[7] == set(everyone) | {"ask"}
    assert menus[8] == set(everyone)
    assert {"watches", "history", "wtest", "admin", "sources", "stats"} <= menus[42]
    assert "ask" not in menus[42]  # the admin's own agent_enabled is not set here

    await set_commands(MenuBot(fail=True), 42, [(7, True)])  # logged, not raised
