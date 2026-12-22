"""Watches from the shell.

    ogoh-watch import FILE     add or update [[watch]] tables from a TOML file (by name)
    ogoh-watch export [FILE]   every watch as TOML
    ogoh-watch run NAME        fetch once and print what the rules say; writes and sends nothing
    ogoh-watch test NAME [MODEL...]   judge the latest elements with each model, side by side
"""

import sys
import tomllib

from sqlalchemy import select

from ogoh import logsetup
from ogoh.db.models import Watch
from ogoh.db.session import init_db, session_scope
from ogoh.watches import ai
from ogoh.watches.model import fprice, short, to_toml
from ogoh.watches.rules import check_rules
from ogoh.watches.runner import save_watch
from ogoh.watches.sources import SOURCES


def main(argv: list[str] | None = None) -> int:
    logsetup.configure()
    cmd, *args = (sys.argv[1:] if argv is None else argv) or ["help"]
    if cmd not in ("import", "export", "run", "test") or (cmd != "export" and not args):
        print(__doc__)
        return 0 if cmd == "help" else 2
    init_db()

    if cmd == "import":
        name = "?"
        try:
            with open(args[0], "rb") as f:
                cfgs = tomllib.load(f).get("watch", [])
            # One transaction: a bad table leaves none of the file applied.
            with session_scope() as session:
                for cfg in cfgs:
                    name = cfg.get("name", "?")
                    current = session.scalar(select(Watch).where(Watch.name == cfg.get("name")))
                    save_watch(session, cfg, current)
        except ValueError as exc:
            print(f"✗ {name}: {exc}", file=sys.stderr)
            return 1
        for cfg in cfgs:
            print("✓", cfg["name"])
        return 0

    if cmd == "export":
        with session_scope() as session:
            configs = list(session.scalars(select(Watch.config).order_by(Watch.name)))
        text = "\n".join("[[watch]]\n" + to_toml(cfg) for cfg in configs)
        if args:
            with open(args[0], "w", encoding="utf-8") as f:
                f.write(text)
        else:
            print(text, end="")
        return 0

    with session_scope() as session:
        watch = session.scalar(select(Watch).where(Watch.name == args[0]))
        cfg = watch.config if watch else None
        rows = ai.sample(session, watch.id) if watch and cmd == "test" else []
    if cfg is None:
        print(f"✗ {args[0]}: watch topilmadi", file=sys.stderr)
        return 1

    if cmd == "test":
        models = args[1:] or (cfg.get("ai") or {}).get("models") or ai.default_models()
        if not (cfg.get("ai") and rows):
            print("✗ watch'da ai.prompt yoki element yo'q", file=sys.stderr)
            return 1
        print(ai.compare_text(rows, ai.compare(cfg["ai"]["prompt"], rows, models)))
        return 0

    items = SOURCES[cfg["source"]](cfg)
    for it in items:
        reason = check_rules(cfg, it)
        print(f"{'🚫' if reason else '✅'} {it.title} {fprice(it.price, it.currency)} {reason}".rstrip())
        print(f"   {it.url}")
        if it.state:
            print(f"   📊 {short(it.state, 100)}")
    print(f"{len(items)} ta element")
    return 0


if __name__ == "__main__":
    sys.exit(main())
