"""Keyword and price rules: an empty string means the element passed, else the reason it didn't."""

from ogoh.watches.model import RawWatchItem


def price_in(it: RawWatchItem, currency: str | None) -> float | None:
    if not currency:
        return it.price
    return it.meta.get(f"price_{currency.lower()}", it.price if it.currency == currency else None)


def check_rules(cfg: dict, it: RawWatchItem) -> str:
    text = f"{it.title}\n{it.text}\n{it.state}".lower()
    if (ws := cfg.get("include_all")) and (miss := [w for w in ws if w.lower() not in text]):
        return f"yo'q: {', '.join(miss)}"
    if (ws := cfg.get("include_any")) and not any(w.lower() in text for w in ws):
        return f"hech biri yo'q: {', '.join(ws)}"
    if bad := [w for w in cfg.get("exclude_any", []) if w.lower() in text]:
        return f"taqiqlangan so'z: {', '.join(bad)}"
    # Unknown price (or no rate for the currency) passes: better a false alarm than a miss.
    p = price_in(it, cfg.get("currency"))
    if p is not None:
        if "price_min" in cfg and p < cfg["price_min"]:
            return f"narx {p:,.0f} < {cfg['price_min']:,}"
        if "price_max" in cfg and p > cfg["price_max"]:
            return f"narx {p:,.0f} > {cfg['price_max']:,}"
    if "state_min" in cfg:
        # Like the price: a state that isn't a number passes.
        try:
            n = float(it.state.replace(" ", ""))
        except ValueError:
            return ""
        if n < cfg["state_min"]:
            return f"holat {it.state} < {cfg['state_min']:g}"
    return ""
