"""Watch sources: each takes a watch config and returns RawWatchItems (WATCH_PLAN.md §9).

Blocking — the runner calls them through asyncio.to_thread.
"""

import functools
import html
import json
import re
import urllib.parse

import httpx

from ogoh.pipeline.extract import _USER_AGENT
from ogoh.sources.rss import RssSource
from ogoh.watches.model import RawWatchItem

_TIMEOUT = 30.0
# Timeouts are per socket read, so a slow endless body needs a byte cap too (as in extract).
_MAX_BYTES = 5_000_000


def get(url: str) -> str:
    with httpx.stream("GET", url, headers={"User-Agent": _USER_AGENT}, timeout=_TIMEOUT,
                      follow_redirects=True) as r:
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


SOURCES = {"olx": olx, "rss": rss}
