"""Watch config: the element shape, validation, and a readable TOML writer (from Tracker)."""

import json
import re
from dataclasses import dataclass, field

from lxml import etree

VERDICT = {"yes": "✅", "maybe": "❓", "no": "❌", "rule": "🚫", "baseline": "⏺", "pending": "⏳"}
# What defines the search: a change re-baselines (the rest only judges what was found).
SEARCH_KEYS = {"source", "mode", "url", "params", "channels", "method", "headers", "body", "items",
               "fields", "scope", "ignore"}
KEYS = SEARCH_KEYS | {"name", "every", "icon", "include_all", "include_any", "exclude_any",
                      "price_min", "price_max", "currency", "state_min", "ai"}
FIELDS = {"id", "title", "text", "url", "price", "currency", "state", "image"}
# `provider/model` prefixes for ai.models; watches.ai builds the providers.
AI_PREFIXES = ("gemini", "groq", "openrouter", "deepseek", "mistral")

# Per source: the shortest interval allowed, in seconds. Being polite to the site is the point.
MIN_EVERY = {"olx": 600, "rss": 300, "telegram": 300, "http_json": 300, "web": 300}


@dataclass
class RawWatchItem:
    """One element as a source hands it over, before any verdict."""

    key: str
    title: str
    text: str = ""
    url: str = ""
    price: float | None = None
    currency: str | None = None
    images: list[str] = field(default_factory=list)
    state: str = ""
    meta: dict = field(default_factory=dict)


def every_s(value) -> int:
    m = re.fullmatch(r"(\d+)([smhd])", str(value).strip())
    if not m:
        raise ValueError(f"every noto'g'ri: {value!r} (masalan: 20m, 6h, 1d)")
    return int(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m[2]]


def check_model_name(name) -> None:
    prefix, _, model = str(name).partition("/")
    if prefix not in AI_PREFIXES or not model:
        raise ValueError(f"ai.models: {name!r} — provayder/model ko'rinishida, provayder: {', '.join(AI_PREFIXES)}")


def _validate_ai(ai) -> None:
    if not isinstance(ai, dict) or set(ai) - {"prompt", "models"}:
        raise ValueError("ai: faqat ai.prompt va ai.models")
    if not (isinstance(ai.get("prompt"), str) and ai["prompt"].strip()):
        raise ValueError("ai.prompt: nima qidirilayotgani matn bilan kerak")
    if "models" in ai:
        if not isinstance(ai["models"], list) or not ai["models"]:
            raise ValueError('ai.models: ro\'yxat, masalan ["gemini/gemini-3.1-flash-lite"]')
        for name in ai["models"]:
            check_model_name(name)


def validate(cfg: dict) -> dict:
    cfg = {"every": "30m", "mode": "new", **cfg}
    if bad := set(cfg) - KEYS:
        raise ValueError(f"noma'lum kalit: {', '.join(sorted(bad))}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", str(cfg.get("name", ""))):
        raise ValueError("name: kichik lotin harflar, raqam, - va _ (40 belgigacha)")
    src = cfg.get("source")
    if src not in MIN_EVERY:
        raise ValueError(f"source: {', '.join(MIN_EVERY)} dan biri")
    if every_s(cfg["every"]) < MIN_EVERY[src]:
        raise ValueError(f"every: {src} uchun eng kami {MIN_EVERY[src] // 60}m")
    if cfg["mode"] not in ("new", "change"):
        raise ValueError('mode: "new" (yangi element) yoki "change" (holati o\'zgargan element)')
    for k in ("include_all", "include_any", "exclude_any"):
        if k in cfg and not (isinstance(cfg[k], list) and all(isinstance(x, str) for x in cfg[k])):
            raise ValueError(f'{k}: so\'zlar ro\'yxati bo\'lishi kerak, masalan ["a", "b"]')
    for k in ("price_min", "price_max", "state_min"):
        if k in cfg and (isinstance(cfg[k], bool) or not isinstance(cfg[k], (int, float))):
            raise ValueError(f"{k}: son bo'lishi kerak")
    for k in ("icon", "url", "currency"):
        if k in cfg and not isinstance(cfg[k], str):
            raise ValueError(f"{k}: matn bo'lishi kerak")
    if "currency" in cfg:
        cfg["currency"] = cfg["currency"].upper()
    if "params" in cfg and not isinstance(cfg["params"], dict):
        raise ValueError("params: jadval bo'lishi kerak, masalan { category_id = 1147 }")
    if "ai" in cfg:
        _validate_ai(cfg["ai"])
    if src == "olx":
        if not (cfg.get("url") or cfg.get("params")):
            raise ValueError("olx: url (olx.uz qidiruv sahifasi manzili) yoki params kerak")
        if cfg.get("url") and not re.match(r"https://(www\.|m\.)?olx\.[a-z.]+/", cfg["url"]):
            raise ValueError("url: https://www.olx.uz/... ko'rinishida bo'lishi kerak")
    if src in ("rss", "http_json", "web") and not str(cfg.get("url", "")).startswith(("http://", "https://")):
        raise ValueError(f"{src}: url (http(s):// bilan boshlanadigan manzil) kerak")
    if src == "telegram":
        _validate_telegram(cfg)
    if src == "http_json":
        _validate_http_json(cfg)
    if src == "web":
        _validate_web(cfg)
    return cfg


def _validate_telegram(cfg: dict) -> None:
    chans = cfg.get("channels")
    if not (isinstance(chans, list) and chans and all(isinstance(c, str) for c in chans)):
        raise ValueError('telegram: channels = ["kanal_nomi", ...] kerak (ochiq kanallar)')
    cfg["channels"] = [c.strip().removeprefix("https://t.me/").removeprefix("@") for c in chans]
    if bad := [c for c in cfg["channels"] if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", c)]:
        raise ValueError(f"channels: kanal nomi noto'g'ri: {', '.join(bad)}")


def _validate_http_json(cfg: dict) -> None:
    cfg["method"] = str(cfg.get("method", "GET")).upper()
    if cfg["method"] not in ("GET", "POST"):
        raise ValueError("method: GET yoki POST")
    headers = cfg.get("headers", {})
    if not (isinstance(headers, dict) and all(isinstance(v, str) for v in headers.values())):
        raise ValueError('headers: jadval, masalan { Accept = "application/json" }')
    if "body" in cfg and not isinstance(cfg["body"], (dict, list)):
        raise ValueError("body: JSON qilib yuboriladigan jadval, masalan { date = \"2026-12-30\" }")
    if not isinstance(cfg.get("items", ""), str):
        raise ValueError('items: ro\'yxat turgan yo\'l, masalan "data.trips" (ildizning o\'zi bo\'lsa "")')
    fields = cfg.get("fields")
    if not (isinstance(fields, dict) and "id" in fields and all(isinstance(v, str) for v in fields.values())):
        raise ValueError('fields: kamida id, masalan { id = "trip_id", title = "time", state = "seats" }')
    if bad := set(fields) - FIELDS:
        raise ValueError(f"fields: noma'lum maydon: {', '.join(sorted(bad))} ({', '.join(sorted(FIELDS))})")


def _validate_web(cfg: dict) -> None:
    for k in ("scope", "ignore"):
        if k in cfg and not isinstance(cfg[k], str):
            raise ValueError(f"{k}: matn bo'lishi kerak")
    try:
        if cfg.get("scope"):
            etree.XPath(cfg["scope"])
        if cfg.get("ignore"):
            re.compile(cfg["ignore"])
    except (etree.XPathSyntaxError, re.error) as exc:
        raise ValueError(f"scope (XPath) yoki ignore (regex) noto'g'ri: {exc}") from exc


# --- TOML writer: tomllib only reads, and a one-line "\n" prompt is painful to edit ---

def _key(k):
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k, ensure_ascii=False)


def _val(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(map(_val, v)) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_val(x)}" for k, x in v.items()) + " }"
    raise ValueError(f"TOML'ga o'girib bo'lmaydi: {v!r}")


def _multiline(v):
    return (isinstance(v, str) and "\n" in v and "'''" not in v
            and not re.search(r"[\x00-\x08\x0b-\x1f\x7f]", v))


def to_toml(d: dict, prefix: str = "") -> str:
    out = []
    for k, v in d.items():
        key = prefix + _key(k)
        if isinstance(v, dict) and any(_multiline(x) for x in v.values()):
            out.append(to_toml(v, key + "."))
        elif _multiline(v):
            out.append(f"{key} = '''\n{v}'''")
        else:
            out.append(f"{key} = {_val(v)}")
    return "\n".join(out) + ("" if prefix else "\n")


# --- display ---

def fprice(price: float | None, currency: str | None) -> str:
    if price is None:
        return ""
    s = f"{price:,.0f}".replace(",", " ")
    return {"USD": f"${s}", "UZS": f"{s} so'm"}.get(currency, f"{s} {currency or ''}".strip())


def short(s: str | None, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n].rstrip() + "…"


def state_line(prev: str | None, state: str | None) -> str:
    """The state for a message: "old → new", or the added lines when the state is a whole page."""
    if not state:
        return f"🔄 {short(prev, 100)} → —" if prev else ""
    if prev is None:
        return "📊 " + short(state, 200)
    if "\n" in state or "\n" in prev:
        old = set(prev.splitlines())
        added = [line for line in state.splitlines() if line not in old]
        return "➕ " + short("\n".join(added), 300) if added else "➖ faqat o'chirilgan qatorlar"
    return f"🔄 {short(prev, 100)} → {short(state, 100)}"
