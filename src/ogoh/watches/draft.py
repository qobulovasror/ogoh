"""/new: a watch drafted by AI from the admin's words, validated and tried before saving (W5).

Blocking — the bot calls these through asyncio.to_thread. Nothing is saved here.
"""

import json
import re
import tomllib

from sqlalchemy import select

from ogoh.config import get_settings
from ogoh.db.models import Watch
from ogoh.db.session import session_scope
from ogoh.watches import ai, samples
from ogoh.watches.model import short, validate
from ogoh.watches.rules import check_rules
from ogoh.watches.sources import SOURCES, _html, get

_URL = re.compile(r"https?://[^\s<>\"']+")
_TRIES = 2  # a rejected draft goes back once, with the validator's message


def hint(request: str) -> str:
    """What the request's link points at, so the AI picks the right source. Unknown sites are fetched."""
    m = _URL.search(request)
    if not m:
        return "Havola berilmagan."
    url = m[0].rstrip(".,;)")
    if re.match(r"https://(www\.|m\.)?olx\.[a-z.]+/", url):
        return f'{url} — OLX qidiruv sahifasi: source = "olx", url shu manzil.'
    if tg := re.fullmatch(r"https://t\.me/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})/?", url):
        return f'{url} — ochiq Telegram kanal: source = "telegram", channels = ["{tg[1]}"].'
    try:
        page = get(url)
    except Exception as exc:
        return f"{url} — ochilmadi ({short(str(exc), 120)})."
    head = page.lstrip()[:1000]
    if re.search(r"<(rss|feed)\b", head):
        return f'{url} — RSS/Atom feed: source = "rss".'
    if head.startswith(("{", "[")):
        return f'{url} — JSON: source = "http_json". {_json_outline(page)}'
    return f'{url} — HTML sahifa: source = "web". {_html_outline(page)}'


def _json_outline(page: str) -> str:
    try:
        data = json.loads(page)
    except ValueError:
        return ""
    lists = [("", data)] if isinstance(data, list) else []
    if isinstance(data, dict):  # lists at the top or one level down, e.g. "data.trips"
        for k, v in data.items():
            pairs = v.items() if isinstance(v, dict) else []
            lists += [(k, v)] if isinstance(v, list) else [(f"{k}.{k2}", v2) for k2, v2 in pairs]
    lists = [(k, v) for k, v in lists if isinstance(v, list)]
    parts = [f'items = "{k}": {len(v)} ta, birinchisining kalitlari: '
             + ", ".join(list(v[0])[:15]) for k, v in lists if v and isinstance(v[0], dict)]
    return "; ".join(parts[:3])


def _html_outline(page: str) -> str:
    try:
        doc = _html(page)
    except Exception:
        return ""
    title = " ".join((doc.findtext(".//title") or "").split())
    spots = []
    for el in doc.xpath("//main | //*[@id]"):
        links = len(el.xpath(".//a[@href]"))
        if links >= 3:
            path = "//main" if el.tag == "main" else f"//{el.tag}[@id='{el.get('id')}']"
            spots.append((links, path))
    spots.sort(reverse=True)
    where = ", ".join(f"{p} ({n} havola)" for n, p in spots[:6])
    return f"Sarlavha: {short(title, 100)}." + (f" Havolasi ko'p qismlar (scope uchun): {where}." if where else "")


def build_prompt(request: str, link: str, names: set[str], previous: str = "", error: str = "") -> str:
    keys = "\n".join(f"- {k}: {d}" for k, d in samples.KEYS)
    shown = "\n\n".join(f"# {k}\n{v}" for k, v in samples.EXAMPLES.items())
    taken = ", ".join(sorted(names)) or "yo'q"
    retry = (f"\n\nPREVIOUS DRAFT, REJECTED: {error}\nFix it.\n```toml\n{previous}\n```"
             if error else "")
    return f"""\
KEYS
{keys}
Do not set ai.models: the default model chain is used.

SAMPLES
{shown}

NAMES ALREADY TAKEN (pick another): {taken}

LINK
{link}

REQUEST
{request.strip()}{retry}"""


def make(request: str) -> tuple[dict, str]:
    """A validated config and the AI's note. Raises ValueError with a reason fit for the admin."""
    with session_scope() as session:
        if ai.calls_today(session) >= get_settings().watch_ai_daily_limit:
            raise ValueError("bugungi AI limiti tugadi (WATCH_AI_DAILY_LIMIT)")
        names = set(session.scalars(select(Watch.name)))
    llm = ai.chain(None)
    link = hint(request)
    previous = error = ""
    for _ in range(_TRIES):
        try:
            draft = llm.draft_watch(build_prompt(request, link, names, previous, error))
        except Exception as exc:
            _count(llm.model, ok=False)
            raise ValueError(f"AI javob bermadi: {short(f'{type(exc).__name__}: {exc}', 200)}") from exc
        _count(llm.model, ok=True)
        try:
            parsed = tomllib.loads(draft.toml)
            cfg = validate(parsed)
        except (tomllib.TOMLDecodeError, ValueError, TypeError) as exc:
            previous, error = draft.toml, str(exc)
            continue
        cfg = {k: cfg[k] for k in dict.fromkeys([*parsed, *cfg])}  # the AI's order, defaults last
        if isinstance(cfg.get("ai"), dict):
            cfg["ai"].pop("models", None)
        cfg["name"] = _free_name(cfg["name"], names)
        return cfg, draft.note
    raise ValueError(f"AI to'g'ri qoralama tuza olmadi: {error}")


def _count(model: str, ok: bool) -> None:
    with session_scope() as session:
        ai.count_call(session, model, ok)


def _free_name(name: str, taken: set[str]) -> str:
    base, n = name[:37].rstrip("-_"), 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def trial(cfg: dict) -> str:
    """One fetch with the draft: what the watch would see right now."""
    try:
        items = SOURCES[cfg["source"]](cfg)
    except Exception as exc:
        return f"⚠️ Manba ochilmadi: {short(str(exc), 200)}"
    passed = [it for it in items if not check_rules(cfg, it)]
    lines = [f"🔎 Sinov: {len(items)} ta element, qoidadan {len(passed)} tasi o'tdi."]
    lines += [f"• {short(it.title, 80)}" for it in passed[:3]]
    return "\n".join(lines)
