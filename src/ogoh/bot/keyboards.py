import hashlib
from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ogoh.taxonomy import TAGS

TOPIC_PREFIX = "topic"
FREQ_PREFIX = "freq"
VOTE_PREFIX = "vote"
LANG_PREFIX = "lang"
HOUR_PREFIX = "hour"
TZ_PREFIX = "tz"
LEVEL_PREFIX = "level"
WATCH_PREFIX = "w"  # w:<act>:<watch_id>[:offset], admin only
DRAFT_PREFIX = "wn"  # wn:save / wn:drop, the /new draft, admin only
DONE = "done"

_FREQ_LABELS = {
    "instant": "Darhol (faqat muhimi)",
    "daily": "Kunlik",
    "weekly": "Haftalik",
    "off": "O'chirilgan",
}


def topics_keyboard(selected: set[str]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for tag in TAGS:
        mark = "✅" if tag.key in selected else "▫️"
        builder.button(text=f"{mark} {tag.label_uz}", callback_data=f"{TOPIC_PREFIX}:{tag.key}")
    builder.adjust(2)
    builder.button(text="Tayyor", callback_data=DONE)
    return builder.as_markup()


def freq_keyboard(current: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for mode, label in _FREQ_LABELS.items():
        mark = "✅" if mode == current else "▫️"
        builder.button(text=f"{mark} {label}", callback_data=f"{FREQ_PREFIX}:{mode}")
    builder.adjust(1)
    return builder.as_markup()


def freq_label(mode: str) -> str:
    return _FREQ_LABELS.get(mode, mode)


_LANG_LABELS = {"uz": "O'zbekcha", "en": "English"}


def lang_keyboard(current: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for code, label in _LANG_LABELS.items():
        mark = "✅" if code == current else "▫️"
        builder.button(text=f"{mark} {label}", callback_data=f"{LANG_PREFIX}:{code}")
    builder.adjust(1)
    return builder.as_markup()


def lang_label(code: str) -> str:
    return _LANG_LABELS.get(code, code)


def hour_keyboard(current: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for hour in range(24):
        mark = "✅ " if hour == current else ""
        builder.button(text=f"{mark}{hour:02d}:00", callback_data=f"{HOUR_PREFIX}:{hour}")
    builder.adjust(6)
    return builder.as_markup()


# A curated set rather than the full zoneinfo list: a few hundred buttons is not a
# picker. Covers this bot's readers and the common diaspora hops. Anyone elsewhere
# keeps the default and their digest still lands, an hour or two off.
_ZONES: dict[str, str] = {
    "Asia/Tashkent": "Toshkent",
    "Asia/Almaty": "Almati",
    "Europe/Moscow": "Moskva",
    "Asia/Istanbul": "Istanbul",
    "Asia/Dubai": "Dubay",
    "Europe/London": "London",
    "America/New_York": "Nyu-York",
    "UTC": "UTC",
}


def tz_keyboard(current: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for zone, label in _ZONES.items():
        mark = "✅ " if zone == current else ""
        builder.button(text=f"{mark}{label}", callback_data=f"{TZ_PREFIX}:{zone}")
    builder.adjust(2)
    return builder.as_markup()


# The thresholds worth offering. The rubric in prompts.py scores in even steps, so
# 8 is "launches and limit changes only", 6 the everyday floor, 4 the merely
# interesting. Free-form 0-10 would be a slider nobody would tune sensibly.
_LEVELS: dict[int, str] = {
    8: "Faqat eng muhimi (8+)",
    6: "Muvozanat (6+)",
    4: "Ko'proq (4+)",
}


def level_keyboard(current: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for level, label in _LEVELS.items():
        mark = "✅ " if level == current else ""
        builder.button(text=f"{mark}{label}", callback_data=f"{LEVEL_PREFIX}:{level}")
    builder.adjust(1)
    return builder.as_markup()


def level_label(level: int) -> str:
    return _LEVELS.get(level, f"{level}+")


# What the callbacks accept — the picker is the whole menu, so anything off it is a
# stale or forged callback and is refused rather than written to the row.
ZONE_KEYS: frozenset[str] = frozenset(_ZONES)
LEVEL_KEYS: frozenset[int] = frozenset(_LEVELS)


def feedback_keyboard(entries: Sequence) -> InlineKeyboardMarkup | None:
    """A 👍/👎 pair per story, numbered to match the digest text, two stories a row.

    Telegram attaches a keyboard to a message, not to a paragraph inside it, so
    the numbering is what ties a button to the story it is about.
    """
    if not entries:
        return None

    builder = InlineKeyboardBuilder()
    for position, entry in enumerate(entries, start=1):
        cluster = entry.item.cluster_id or entry.item.id
        builder.add(
            InlineKeyboardButton(text=f"{position} 👍", callback_data=f"{VOTE_PREFIX}:{cluster}:1"),
            InlineKeyboardButton(text=f"{position} 👎", callback_data=f"{VOTE_PREFIX}:{cluster}:-1"),
        )
    builder.adjust(4)
    return builder.as_markup()


def key_digest(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def watch_item_keyboard(watch_id: int, key: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👍", callback_data=f"{WATCH_PREFIX}:u:{watch_id}:{key_digest(key)}")
    builder.button(text="👎", callback_data=f"{WATCH_PREFIX}:d:{watch_id}:{key_digest(key)}")
    builder.button(text="⏸ watch'ni to'xtatish", callback_data=f"{WATCH_PREFIX}:p:{watch_id}")
    builder.adjust(2, 1)
    return builder.as_markup()


def watch_keyboard(watch_id: int, enabled: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if enabled:
        builder.button(text="⏸ to'xtat", callback_data=f"{WATCH_PREFIX}:p:{watch_id}")
    else:
        builder.button(text="▶️ yoq", callback_data=f"{WATCH_PREFIX}:r:{watch_id}")
    builder.button(text="🔍 tekshir", callback_data=f"{WATCH_PREFIX}:c:{watch_id}")
    builder.button(text="📜 tarix", callback_data=f"{WATCH_PREFIX}:h:{watch_id}:0")
    return builder.as_markup()


def watch_draft_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Saqlash", callback_data=f"{DRAFT_PREFIX}:save")
    builder.button(text="❌ Bekor", callback_data=f"{DRAFT_PREFIX}:drop")
    return builder.as_markup()


def watch_history_keyboard(watch_id: int, offset: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Keyingi ▶", callback_data=f"{WATCH_PREFIX}:h:{watch_id}:{offset}")
    return builder.as_markup()


def watch_pick_keyboard(watches: Sequence[tuple[int, str]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for watch_id, name in watches:
        builder.button(text=name, callback_data=f"{WATCH_PREFIX}:h:{watch_id}:0")
    builder.adjust(1)
    return builder.as_markup()
