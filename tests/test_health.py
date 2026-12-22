"""Pipeline health: one run at a time across processes, and the admin hears when it breaks."""

import pytest

from ogoh.bot import main
from ogoh.config import Settings
from ogoh.worker import PipelineStats, _exclusive, _lock_path

ADMIN = 99


class AlertBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


@pytest.fixture
def bot(monkeypatch):
    monkeypatch.setattr(main, "_failures", 0)
    monkeypatch.setattr(main, "get_settings", lambda: Settings(admin_telegram_id=ADMIN))
    return AlertBot()


async def test_the_admin_hears_once_after_three_bad_runs_and_once_on_recovery(bot):
    for _ in range(5):
        await main.report_health(bot, False)
    assert len(bot.sent) == 1 and bot.sent[0][1].startswith("⚠️")

    await main.report_health(bot, True)
    await main.report_health(bot, True)
    assert [chat for chat, _ in bot.sent] == [ADMIN, ADMIN]
    assert bot.sent[-1][1].startswith("✅")


async def test_a_single_bad_run_is_not_news(bot):
    for ok in (False, False, True, False, True):
        await main.report_health(bot, ok)
    assert bot.sent == []


async def _tick_with(monkeypatch, bot, pipeline):
    async def deliver(_bot):
        return 0

    monkeypatch.setattr(main, "run_pipeline", pipeline)
    monkeypatch.setattr(main, "deliver_due_digests", deliver)
    for _ in range(3):
        await main._tick(bot)


async def test_failed_llm_batches_count_as_a_bad_run(monkeypatch, bot):
    await _tick_with(monkeypatch, bot, lambda: PipelineStats(skipped=20))
    assert len(bot.sent) == 1


async def test_a_raising_pipeline_counts_as_a_bad_run(monkeypatch, bot):
    def boom():
        raise RuntimeError("feed parser exploded")

    await _tick_with(monkeypatch, bot, boom)
    assert len(bot.sent) == 1


async def test_a_run_skipped_for_another_process_is_neither_good_nor_bad(monkeypatch, bot):
    monkeypatch.setattr(main, "_failures", 2)
    await _tick_with(monkeypatch, bot, lambda: PipelineStats(busy=True))
    assert bot.sent == [] and main._failures == 2


def test_only_one_holder_of_the_pipeline_lock(tmp_path):
    path = _lock_path(f"sqlite:///{tmp_path / 'ogoh.db'}")
    with _exclusive(path) as first, _exclusive(path) as second:
        assert first and not second
    with _exclusive(path) as again:
        assert again


def test_no_lock_without_a_database_file():
    assert _lock_path("sqlite://") is None
    assert _lock_path("postgresql://u@h/db") is None
