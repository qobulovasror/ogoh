"""Watch sources: each takes a watch config and returns RawWatchItems (WATCH_PLAN.md §9).

Blocking — the runner calls them through asyncio.to_thread.
"""

import functools
import html
import json
import re
import urllib.parse

import httpx
import lxml.html

from ogoh.pipeline.extract import _USER_AGENT
from ogoh.sources.rss import RssSource
from ogoh.watches.model import RawWatchItem, short

_TIMEOUT = 30.0
# Timeouts are per socket read, so a slow endless body needs a byte cap too (as in extract).
_MAX_BYTES = 5_000_000


def get(url: str, method: str = "GET", headers: dict | None = None, body=None) -> str:
    with httpx.stream(method, url, headers={"User-Agent": _USER_AGENT, **(headers or {})}, json=body,
                      timeout=_TIMEOUT, follow_redirects=True) as r:
        if r.is_error:
            head = next(r.iter_bytes(), b"")[:600].decode("utf-8", "replace")
            body = re.sub(r"<[^>]+>|\s+", " ", head).strip()
            raise RuntimeError(f"HTTP {r.status_code} {urllib.parse.urlsplit(url).netloc}: {body[:200]}")
        chunks, read = [], 0
        for chunk in r.iter_bytes():
            read += len(chunk)
            if read > _MAX_BYTES:
                raise RuntimeError(f"javob {_MAX_BYTES} baytdan katta: {url}")
            chunks.append(chunk)
        return b"".join(chunks).decode(r.encoding or "utf-8", "replace")


def clean_html(s: str | None) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", s or ""))).strip()


# --- olx ---

def olx_query(url: str) -> dict:
    """Turns the filters in an olx.uz search URL into API parameters."""
    u = urllib.parse.urlsplit(url)
    q = {}
    for k, v in urllib.parse.parse_qsl(u.query):
        m = re.fullmatch(r"search\[([^\]]+)\](.*)", k)
        if m and m[1] != "order":
            q[m[1] + m[2]] = v
        elif k == "currency":
            q[k] = v
    if m := re.search(r"/q-([^/]+)", u.path):
        q["query"] = urllib.parse.unquote(m[1]).replace("-", " ")
    return q


@functools.lru_cache(maxsize=64)
def olx_ids(url: str) -> dict:
    """Category and place ids are only in the page HTML."""
    h = get(url)
    ids = {}
    for k in ("category_id", "region_id", "city_id", "district_id"):
        m = re.search(k + r"\W{1,6}(\d+)", h)
        if m and m[1] != "0":
            ids[k] = m[1]
    if not ids:
        # Raised, not cached: an empty set would widen the search to all of OLX.
        raise RuntimeError(f"olx: sahifada kategoriya/joy id topilmadi: {url}")
    return ids


def olx_params(cfg: dict) -> dict:
    p = {}
    if url := cfg.get("url"):
        path = urllib.parse.urlsplit(url).path
        if [s for s in path.split("/") if s and s != "list" and not s.startswith("q-")]:
            p.update(olx_ids(url.split("?")[0]))
        p.update(olx_query(url))
    p.update({k: str(v) for k, v in cfg.get("params", {}).items()})
    return {**p, "limit": 50, "sort_by": "created_at:desc"}


def olx_items(data: list[dict]) -> list[RawWatchItem]:
    prices = [next((p.get("value") or {} for p in o.get("params", []) if p.get("key") == "price"), {})
              for o in data]
    # so'm/$ rate, taken from the converted_value of $ listings
    rate = next((v["converted_value"] / v["value"] for v in prices if v.get("currency") == "UYE"
                 and v.get("value") and (v.get("converted_value") or 0) > v["value"] * 1000), None)
    items = []
    for o, pv in zip(data, prices):
        if (o.get("promotion") or {}).get("top_ad"):
            continue  # ponytail: promoted copy dropped, assumes the ad is also in the plain list
        price = pv.get("value")
        cur = {"UYE": "USD"}.get(pv.get("currency"), pv.get("currency"))
        meta = {p["key"]: str((p.get("value") or {}).get("label") or "").strip()
                for p in o.get("params", []) if p.get("key") != "price"}
        if price and rate and cur in ("USD", "UZS"):
            meta["price_usd"] = price if cur == "USD" else price / rate
            meta["price_uzs"] = price if cur == "UZS" else price * rate
        loc = o.get("location") or {}
        place = ", ".join(x for x in ((loc.get("city") or {}).get("name"),
                                      (loc.get("district") or {}).get("name")) if x)
        text = clean_html(o.get("description"))
        items.append(RawWatchItem(
            key=f"olx:{o['id']}", title=o.get("title", ""), url=o.get("url", ""),
            text=f"📍 {place}\n{text}" if place else text, price=price, currency=cur, meta=meta,
            images=[ph["link"].replace("{width}", "1000").replace("{height}", "750")
                    for ph in o.get("photos", [])[:10]],
        ))
    return items


def olx(cfg: dict) -> list[RawWatchItem]:
    host = urllib.parse.urlsplit(cfg.get("url") or "https://www.olx.uz/").netloc
    data = json.loads(get(f"https://{host}/api/v1/offers/?" + urllib.parse.urlencode(olx_params(cfg))))
    # ponytail: page 1 only (50); more than 50 new listings in one interval and the rest are missed
    return olx_items(data["data"])


# --- rss ---

def rss(cfg: dict) -> list[RawWatchItem]:
    return [RawWatchItem(key=it.uid or it.url, title=it.title, text=it.text or "", url=it.url)
            for it in RssSource(cfg["name"], cfg["url"]).fetch()]


# --- telegram: public channels through t.me/s, no login ---

def _html(page: str):
    # lxml refuses a str that still carries its XML encoding declaration.
    return lxml.html.fromstring(re.sub(r"^\s*<\?xml[^>]*>", "", page))


def _text(el) -> str:
    for br in el.iter("br"):
        br.tail = "\n" + (br.tail or "")
    return "\n".join(line.strip() for line in el.text_content().splitlines()).strip()


def telegram_items(page: str) -> list[RawWatchItem]:
    items = []
    for post in _html(page).xpath("//div[@data-post]"):
        pid = post.get("data-post")
        # The last one: a quoted reply, if any, comes before the post's own text.
        texts = post.xpath(".//div[contains(@class, 'js-message_text')]")
        text = _text(texts[-1]) if texts else ""
        styles = post.xpath(".//*[contains(@class, 'message_photo_wrap') or "
                            "contains(@class, 'message_video_thumb')]/@style")
        images = [u for st in styles for u in re.findall(r"url\('([^']+)'\)", st)]
        first, _, rest = text.partition("\n")
        title = short(first, 150)
        items.append(RawWatchItem(
            key=f"tg:{pid}", title=title or ("📷" if images else "(matnsiz post)"),
            text=rest.strip() if title == first else text, url=f"https://t.me/{pid}", images=images[:10],
        ))
    return items


def telegram(cfg: dict) -> list[RawWatchItem]:
    items = []
    for ch in cfg["channels"]:
        # A missing or private channel redirects to its card, which has no posts.
        if not (got := telegram_items(get(f"https://t.me/s/{ch}"))):
            raise RuntimeError(f"telegram: {ch} da post yo'q (kanal yopiq, yo'q yoki bo'sh)")
        items += got
    return items


# --- http_json: any JSON API, mapped by `items` and `fields` ---

def pick(data, path: str):
    """`a.b.0.c` into nested JSON; None when a step is missing."""
    for part in filter(None, path.split(".")):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def _num(v) -> float | None:
    try:
        return float(str(v).replace(" ", "")) if v not in (None, "") else None
    except ValueError:
        return None


def http_json_items(data, cfg: dict) -> list[RawWatchItem]:
    rows = pick(data, cfg.get("items", ""))
    if not isinstance(rows, list):
        raise RuntimeError(f"http_json: items = {cfg.get('items', '')!r} ro'yxat emas")
    fields = cfg["fields"]

    def val(row, k) -> str:
        v = pick(row, fields[k]) if k in fields else None
        return "" if v is None else str(v)

    items = []
    for row in rows:
        if not (key := val(row, "id")):
            continue
        url, image = val(row, "url"), val(row, "image")
        items.append(RawWatchItem(
            key=f"json:{key}"[:256], title=val(row, "title") or key, text=val(row, "text"),
            url=urllib.parse.urljoin(cfg["url"], url) if url else "",
            price=_num(pick(row, fields["price"])) if "price" in fields else None,
            currency=val(row, "currency").upper() or None, state=val(row, "state"),
            images=[urllib.parse.urljoin(cfg["url"], image)] if image else [],
        ))
    return items


def http_json(cfg: dict) -> list[RawWatchItem]:
    page = get(cfg["url"], cfg.get("method", "GET"), cfg.get("headers"), cfg.get("body"))
    return http_json_items(json.loads(page), cfg)


# --- web: any page; mode=new → its links, mode=change → its text ---

_PAGE_STATE_CHARS = 20_000


def web_items(page: str, cfg: dict) -> list[RawWatchItem]:
    doc = _html(page)
    doc.make_links_absolute(cfg["url"])
    for junk in doc.xpath("//script | //style | //noscript | //template"):
        junk.drop_tree()
    roots = [r for r in doc.xpath(cfg["scope"]) if hasattr(r, "iter")] if cfg.get("scope") else [doc]
    if not roots:
        raise RuntimeError(f"web: scope {cfg['scope']!r} sahifada topilmadi")
    ignore = re.compile(cfg["ignore"]) if cfg.get("ignore") else None

    if cfg.get("mode") == "change":
        lines = [line for r in roots for line in _text(r).splitlines()]
        if ignore:
            lines = [ignore.sub("", line).strip() for line in lines]
        state = "\n".join(line for line in lines if line)[:_PAGE_STATE_CHARS]
        title = " ".join((doc.findtext(".//title") or "").split())
        return [RawWatchItem(key=cfg["url"][:256], title=title or cfg["url"], url=cfg["url"], state=state)]

    items, seen = [], set()
    for r in roots:
        for a in r.iter("a"):
            href, title = a.get("href", "").split("#")[0], " ".join(a.text_content().split())
            if not (title and href.startswith(("http://", "https://"))) or href in seen:
                continue
            if ignore and (ignore.search(title) or ignore.search(href)):
                continue
            seen.add(href)
            items.append(RawWatchItem(key=href[:256], title=title, url=href))
    return items


def web(cfg: dict) -> list[RawWatchItem]:
    return web_items(get(cfg["url"]), cfg)


SOURCES = {"olx": olx, "rss": rss, "telegram": telegram, "http_json": http_json, "web": web}
