"""W5 /new: AI drafts a watch from the admin's words; it is validated and tried before saving."""

import html
import json

import httpx
import pytest
from sqlalchemy import select
from stubs import StubCallback, StubCommand, StubMessage

from ogoh.bot import watch_handlers
from ogoh.config import Settings
from ogoh.db.models import Watch, WatchAIUsage
from ogoh.llm.base import WatchDraft
from ogoh.llm.groq import GroqProvider
from ogoh.watches import draft
from ogoh.watches.model import RawWatchItem
from ogoh.watches.runner import save_watch

OLX = "https://www.olx.uz/list/q-macbook/"
GOOD = f'name = "macbook"\nsource = "olx"\nurl = "{OLX}"\nevery = "20m"\nprice_max = 700\n'


class FakeLLM:
    model = "fake/m"

    def __init__(self, *tomls):
        self.tomls, self.prompts = list(tomls), []

    def draft_watch(self, prompt):
        self.prompts.append(prompt)
        return WatchDraft(self.tomls.pop(0), "M1 deb taxmin qildim")


@pytest.fixture
def llm(monkeypatch):
    def use(*tomls):
        fake = FakeLLM(*tomls)
        monkeypatch.setattr(draft.ai, "chain", lambda models: fake)
        return fake
    return use


def test_a_rejected_draft_goes_back_once_with_the_reason(session, llm):
    fake = llm(GOOD.replace('"20m"', '"1m"'), GOOD)

    cfg, note = draft.make(f"{OLX} macbook 700$ gacha")

    assert cfg["source"] == "olx" and cfg["price_max"] == 700 and note
    assert list(cfg)[:3] == ["name", "source", "url"]  # the AI's order, defaults after
    assert len(fake.prompts) == 2
    assert "REJECTED" in fake.prompts[1] and "eng kami" in fake.prompts[1]
    assert "OLX qidiruv sahifasi" in fake.prompts[0] and "KEYS" in fake.prompts[0]
    assert session.scalar(select(WatchAIUsage.calls)) == 2


def test_two_bad_drafts_give_up(session, llm):
    llm("not = toml = at all", 'name = "x"')
    with pytest.raises(ValueError, match="tuza olmadi"):
        draft.make(f"{OLX} macbook")


def test_a_taken_name_gets_a_suffix_and_models_are_dropped(session, llm):
    save_watch(session, {"name": "macbook", "source": "olx", "url": OLX, "every": "20m"})
    session.commit()
    fake = llm(GOOD + 'ai.prompt = "M1"\nai.models = ["groq/x"]\n')

    cfg, _ = draft.make(f"{OLX} macbook")

    assert cfg["name"] == "macbook-2" and cfg["ai"] == {"prompt": "M1"}
    assert "macbook" in fake.prompts[0].split("NAMES ALREADY TAKEN")[1].splitlines()[0]


def test_the_daily_limit_stops_a_draft(session, llm, monkeypatch):
    fake = llm(GOOD)
    monkeypatch.setattr(draft, "get_settings", lambda: Settings(watch_ai_daily_limit=0))
    with pytest.raises(ValueError, match="limiti"):
        draft.make(f"{OLX} macbook")
    assert fake.prompts == []


@pytest.mark.parametrize("page, expected", [
    ('<?xml version="1.0"?><rss><channel></channel></rss>', 'source = "rss"'),
    ('{"data": {"trips": [{"id": 1, "seats": 3}]}}', 'items = "data.trips": 1 ta, birinchisining kalitlari: id, seats'),
    ("<html><head><title>Yangiliklar</title></head><body><div id='news'><a href='/1'>1</a>"
     "<a href='/2'>2</a><a href='/3'>3</a></div></body></html>", "//div[@id='news'] (3 havola)"),
])
def test_the_link_hint_says_what_the_page_is(monkeypatch, page, expected):
    monkeypatch.setattr(draft, "get", lambda url: page)
    assert expected in draft.hint("https://example.uz/x kerak")


def test_known_links_are_not_fetched(monkeypatch):
    def no_fetch(url):
        raise AssertionError("fetched")

    monkeypatch.setattr(draft, "get", no_fetch)
    assert 'source = "olx"' in draft.hint(f"{OLX}, 700$ gacha")
    assert 'channels = ["kanal_nomi"]' in draft.hint("https://t.me/s/kanal_nomi yangiliklar")
    assert draft.hint("faqat so'z") == "Havola berilmagan."


def test_trial_shows_what_the_draft_would_find(monkeypatch):
    items = [RawWatchItem("1", "MacBook M1"), RawWatchItem("2", "MacBook ремонт")]
    monkeypatch.setitem(draft.SOURCES, "olx", lambda cfg: items)
    text = draft.trial({"source": "olx", "exclude_any": ["ремонт"]})
    assert "2 ta element, qoidadan 1 tasi" in text and "MacBook M1" in text

    def down(cfg):
        raise RuntimeError("HTTP 403")

    monkeypatch.setitem(draft.SOURCES, "olx", down)
    assert draft.trial({"source": "olx"}).startswith("⚠️ Manba ochilmadi: HTTP 403")


async def test_new_drafts_then_save_stores_and_runs_the_watch(session, monkeypatch):
    monkeypatch.setattr(watch_handlers, "_drafts", {})
    cfg = draft.validate({"name": "macbook", "source": "olx", "url": OLX, "every": "20m"})
    monkeypatch.setattr(draft, "make", lambda request: (dict(cfg), "taxmin"))
    monkeypatch.setattr(draft, "trial", lambda c: "🔎 Sinov: 3 ta element")
    ran = []

    async def run_watch(bot, watch_id):
        ran.append(watch_id)

    monkeypatch.setattr(watch_handlers, "run_watch", run_watch)

    usage = StubMessage()
    await watch_handlers.handle_new(usage, StubCommand(args=None))
    assert "Ishlatish" in usage.replies[0]

    message = StubMessage()
    await watch_handlers.handle_new(message, StubCommand(args=f"{OLX} macbook"))
    shown = html.unescape(message.replies[-1])
    assert shown.startswith('<pre>name = "macbook"') and "Sinov" in shown

    callback = StubCallback(data="wn:save")
    await watch_handlers.handle_draft_button(callback)
    saved = session.scalar(select(Watch).where(Watch.name == "macbook"))
    assert saved is not None and ran == [saved.id] and callback.answered == ["✅ saqlandi"]

    again = StubCallback(data="wn:save")  # the draft is used up
    await watch_handlers.handle_draft_button(again)
    assert "topilmadi" in again.answered[0]


async def test_drop_saves_nothing(session, monkeypatch):
    monkeypatch.setattr(watch_handlers, "_drafts", {})
    cfg = draft.validate({"name": "rss-x", "source": "rss", "url": "https://example.uz/feed"})
    monkeypatch.setattr(draft, "make", lambda request: (cfg, ""))
    monkeypatch.setattr(draft, "trial", lambda c: "")
    await watch_handlers.handle_new(StubMessage(), StubCommand(args="https://example.uz/feed"))

    callback = StubCallback(data="wn:drop")
    await watch_handlers.handle_draft_button(callback)
    assert callback.answered == ["bekor qilindi"]
    assert session.scalar(select(Watch)) is None


async def test_a_failed_draft_says_why(session, monkeypatch):
    def fail(request):
        raise ValueError("AI javob bermadi: 429")

    monkeypatch.setattr(draft, "make", fail)
    message = StubMessage()
    await watch_handlers.handle_new(message, StubCommand(args="x"))
    assert message.replies[-1] == "❌ AI javob bermadi: 429"


def test_openai_compatible_draft_watch():
    def handler(request):
        body = json.loads(request.content)
        assert '"toml"' in body["messages"][1]["content"]
        content = json.dumps({"toml": GOOD, "note": " taxmin "})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    llm = GroqProvider("k", "m", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert llm.draft_watch("REQUEST") == WatchDraft(GOOD, "taxmin")
