"""Watch config: the element shape, validation, and a readable TOML writer (from Tracker)."""

import json
import re
from dataclasses import dataclass, field

VERDICT = {"yes": "✅", "maybe": "❓", "no": "❌", "rule": "🚫", "baseline": "⏺", "pending": "⏳"}
KEYS = {"name", "source", "every", "mode", "icon", "url", "params",
        "include_all", "include_any", "exclude_any", "price_min", "price_max", "currency", "ai"}
# `provider/model` prefixes for ai.models; watches.ai builds the providers.
AI_PREFIXES = ("gemini", "groq", "openrouter", "deepseek", "mistral")

# Per source: the shortest interval allowed, in seconds. Being polite to the site is the point.
MIN_EVERY = {"olx": 600, "rss": 300}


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
    if cfg["mode"] != "new":
        raise ValueError('mode: hozircha faqat "new" ("change" W3 da)')
    for k in ("include_all", "include_any", "exclude_any"):
        if k in cfg and not (isinstance(cfg[k], list) and all(isinstance(x, str) for x in cfg[k])):
            raise ValueError(f'{k}: so\'zlar ro\'yxati bo\'lishi kerak, masalan ["a", "b"]')
    for k in ("price_min", "price_max"):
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
    if src == "rss" and not str(cfg.get("url", "")).startswith(("http://", "https://")):
        raise ValueError("rss: url (http(s):// bilan boshlanadigan RSS/Atom manzil) kerak")
    return cfg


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
