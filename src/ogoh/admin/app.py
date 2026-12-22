"""The admin panel: FastAPI, server-rendered, one module of routes.

Auth is a one-time code the bot hands the configured admin (see bot/handlers
handle_admin and admin/auth). Everything past /login is gated by a signed session
cookie. The panel reads and writes the same database the bot and pipeline use,
through the same session_scope, so a change here is a change everywhere.
"""

import logging
import tomllib
from datetime import UTC, datetime, timedelta
from html import escape
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from ogoh.admin import html
from ogoh.admin.auth import SESSION_KEY, session_secret, verify_code
from ogoh.config import Settings, get_settings
from ogoh.db.models import (
    AgentMessage,
    AgentQueryCache,
    AgentUsage,
    Feedback,
    Item,
    ItemEnrichment,
    Source,
    User,
    UserKeyword,
    UserTopic,
    Watch,
    WatchItem,
)
from ogoh.db.session import session_scope
from ogoh.pipeline.digest import as_utc
from ogoh.sources.registry import FETCHERS
from ogoh.taxonomy import TAG_KEYS, TAGS
from ogoh.bot.keyboards import key_digest
from ogoh.watches import ai
from ogoh.watches.model import VERDICT, fprice, short, state_line, to_toml
from ogoh.watches.runner import delete_watch, history, save_watch, vote, watch_rows
from ogoh.worker import run_pipeline

log = logging.getLogger(__name__)

_DIGEST_MODES = ("instant", "daily", "weekly", "off")
_IN_CODE = frozenset(fetcher.name for fetcher in FETCHERS)
_LANGS = ("uz", "en")
_HISTORY_PAGE = 30
# From Tracker: watch pages show third-party text, so no script runs even if escaping slips.
_CSP = ("default-src 'none'; img-src http: https:; style-src 'unsafe-inline'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="Ogoh admin")
    app.add_middleware(SessionMiddleware, secret_key=session_secret(settings), same_site="lax")

    @app.middleware("http")
    async def csp(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = _CSP
        return response

    def _guarded(request: Request) -> RedirectResponse | None:
        if not request.session.get(SESSION_KEY):
            return RedirectResponse("/login", status_code=303)
        return None

    # ---- auth ----------------------------------------------------------------

    @app.get("/login", response_class=HTMLResponse)
    async def login_form(request: Request, error: str = "") -> HTMLResponse:
        if request.session.get(SESSION_KEY):
            return RedirectResponse("/", status_code=303)
        note = f"<p class='flash' style='background:#f7e3e3'>{escape(error)}</p>" if error else ""
        body = (
            "<h1>Ogoh admin</h1>"
            "<p class='muted'>Botda <b>/admin</b> yozib kod ol, shu yerga kirit.</p>"
            f"{note}"
            "<form method='post' action='/login'>"
            "<label>Kirish kodi</label>"
            "<div class='row'><input name='code' autofocus inputmode='numeric' "
            "autocomplete='one-time-code'><button>Kirish</button></div></form>"
        )
        return HTMLResponse(html.page("Kirish", body))

    @app.post("/login")
    async def login_submit(request: Request, code: str = Form("")) -> RedirectResponse:
        with session_scope() as session:
            admin_id = verify_code(session, code, settings.admin_telegram_id)
        if admin_id is None:
            return RedirectResponse("/login?error=Kod+xato+yoki+muddati+o'tgan", status_code=303)
        request.session[SESSION_KEY] = admin_id
        return RedirectResponse("/", status_code=303)

    @app.get("/logout")
    async def logout(request: Request) -> RedirectResponse:
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # ---- dashboard -----------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request, msg: str = "") -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        now = datetime.now(UTC)
        day_ago = now - timedelta(hours=24)
        week_ago = now - timedelta(days=7)

        with session_scope() as session:
            users = session.scalar(select(func.count()).select_from(User)) or 0
            active = session.scalar(
                select(func.count()).select_from(User).where(User.is_active.is_(True))
            ) or 0
            sources = session.scalar(
                select(func.count()).select_from(Source).where(Source.enabled.is_(True))
            ) or 0
            items_total = session.scalar(select(func.count()).select_from(Item)) or 0
            items_day = session.scalar(
                select(func.count()).select_from(Item).where(Item.fetched_at >= day_ago)
            ) or 0
            enriched_day = session.scalar(
                select(func.count())
                .select_from(ItemEnrichment)
                .where(ItemEnrichment.enriched_at >= day_ago)
            ) or 0
            up = session.scalar(
                select(func.count()).select_from(Feedback).where(Feedback.vote == 1)
            ) or 0
            down = session.scalar(
                select(func.count()).select_from(Feedback).where(Feedback.vote == -1)
            ) or 0
            fed_recently = select(Item.source_id).where(Item.fetched_at >= week_ago).distinct()
            quiet = list(
                session.scalars(
                    select(Source.name)
                    .where(Source.enabled.is_(True))
                    .where(Source.id.not_in(fed_recently))
                    .order_by(Source.name)
                )
            )

        def stat(value: int, label: str) -> str:
            return f"<div class='card'><div class='stat'>{value}<br><small>{escape(label)}</small></div></div>"

        cards = (
            stat(users, f"obunachi ({active} faol)")
            + stat(sources, "manba")
            + stat(items_day, "24s yangilik")
            + stat(items_total, "jami item")
            + stat(enriched_day, "24s baholangan")
            + stat(up, "👍")
            + stat(down, "👎")
        )
        quiet_note = (
            "<div class='card'><h2>Jim manbalar ⚠️</h2>"
            + ("".join(f"<span class='tag'>{escape(name)}</span>" for name in quiet) or "yo'q")
            + "</div>"
        )
        flash = f"<p class='flash'>{escape(msg)}</p>" if msg else ""
        run = (
            "<form method='post' action='/run'><button>Pipeline'ni hozir ishga tushir</button>"
            " <span class='muted'>fetch → dedupe → extract → enrich → research</span></form>"
        )
        body = f"<h1>Dashboard</h1>{flash}<div class='grid'>{cards}</div>{quiet_note}{run}"
        return HTMLResponse(html.page("Dashboard", body, active="/"))

    @app.post("/run")
    async def run_now(request: Request) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        stats = await run_in_threadpool(run_pipeline)
        msg = (
            "Pipeline hozir botda ishlayapti — bir ozdan keyin qayta urinib ko'ring."
            if stats.busy
            else f"Run tugadi: {stats.new_items} yangi, {stats.stories} to'plam, "
            f"{stats.enriched} baholandi, {stats.researched} chuqur tahlil."
        )
        return RedirectResponse(f"/?msg={_q(msg)}", status_code=303)

    # ---- sources -------------------------------------------------------------

    @app.get("/sources", response_class=HTMLResponse)
    async def sources_list(request: Request, msg: str = "") -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            rows = list(
                session.scalars(select(Source).order_by(Source.trust_tier, Source.name))
            )
            counts = dict(
                session.execute(
                    select(Item.source_id, func.count(Item.id)).group_by(Item.source_id)
                ).all()
            )
            table_rows = [_source_row(source, counts.get(source.id, 0)) for source in rows]

        flash = f"<p class='flash'>{escape(msg)}</p>" if msg else ""
        add = (
            "<h2>Yangi manba</h2>"
            "<form method='post' action='/sources/add' class='row'>"
            "<div><label>Nomi</label><input name='name' required></div>"
            "<div><label>RSS/Atom URL</label><input name='url' size='40' required></div>"
            "<div><label>Tier</label><input name='trust_tier' type='number' min='1' max='3' value='2' size='2'></div>"
            "<button>Qo'shish</button></form>"
        )
        body = (
            f"<h1>Manbalar</h1>{flash}"
            + html.table(
                ["Nomi", "Tier", "URL", "Item", "Holat", "Amal"], table_rows
            )
            + add
        )
        return HTMLResponse(html.page("Manbalar", body, active="/sources"))

    @app.post("/sources/add")
    async def sources_add(
        request: Request,
        name: str = Form(...),
        url: str = Form(...),
        trust_tier: int = Form(2),
    ) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            exists = session.scalar(select(Source).where(Source.name == name.strip()))
            if exists is not None:
                return RedirectResponse("/sources?msg=" + _q("Bu nomli manba bor"), status_code=303)
            session.add(
                Source(
                    name=name.strip(),
                    url=url.strip(),
                    # Ingest reads panel-added sources as RSS; any other kind was never fetched.
                    kind="rss",
                    trust_tier=_clamp(trust_tier, 1, 3),
                    enabled=True,
                )
            )
        return RedirectResponse("/sources?msg=" + _q("Qo'shildi"), status_code=303)

    @app.post("/sources/{source_id}/update")
    async def sources_update(
        request: Request,
        source_id: int,
        url: str = Form(""),
        trust_tier: int = Form(2),
        enabled: str = Form(""),
    ) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            source = session.get(Source, source_id)
            if source is not None:
                source.enabled = enabled == "on"
                # A source defined in code gets its url and tier back from the
                # registry on every run, so only on/off is the panel's to change.
                if source.name not in _IN_CODE:
                    source.url = url.strip() or source.url
                    source.trust_tier = _clamp(trust_tier, 1, 3)
        return RedirectResponse("/sources?msg=" + _q("Saqlandi"), status_code=303)

    @app.post("/sources/{source_id}/delete")
    async def sources_delete(request: Request, source_id: int) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            source = session.get(Source, source_id)
            if source is None:
                return RedirectResponse("/sources", status_code=303)
            has_items = session.scalar(
                select(func.count()).select_from(Item).where(Item.source_id == source_id)
            )
            if has_items:
                # Items carry a foreign key to the source; deleting it would orphan
                # them. Disabling is the reversible, non-destructive equivalent.
                source.enabled = False
                msg = "Itemlari bor — o'chirish o'rniga o'chirib qo'yildi (disabled)"
            else:
                session.delete(source)
                msg = "O'chirildi"
        return RedirectResponse("/sources?msg=" + _q(msg), status_code=303)

    # ---- items ---------------------------------------------------------------

    @app.get("/items", response_class=HTMLResponse)
    async def items_list(
        request: Request, source_id: int = 0, min_importance: int = 0, limit: int = 50
    ) -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        limit = _clamp(limit, 1, 200)
        with session_scope() as session:
            source_options = [(0, "— barcha manba —")] + [
                (s.id, s.name)
                for s in session.scalars(select(Source).order_by(Source.name))
            ]
            stmt = (
                select(Item, ItemEnrichment)
                .outerjoin(ItemEnrichment, ItemEnrichment.item_id == Item.id)
                .order_by(
                    func.coalesce(Item.published_at, Item.fetched_at).desc(), Item.id.desc()
                )
            )
            if source_id:
                stmt = stmt.where(Item.source_id == source_id)
            if min_importance:
                stmt = stmt.where(ItemEnrichment.importance >= min_importance)
            rows = session.execute(stmt.limit(limit)).all()
            table_rows = [_item_row(item, enr) for item, enr in rows]

        filters = (
            "<form method='get' action='/items' class='row'>"
            "<div><label>Manba</label>"
            f"{_select('source_id', source_options, source_id)}</div>"
            "<div><label>Min importance</label>"
            f"<input name='min_importance' type='number' min='0' max='10' value='{min_importance}' size='2'></div>"
            f"<input type='hidden' name='limit' value='{limit}'>"
            "<button>Filtr</button></form>"
        )
        body = (
            "<h1>Yangiliklar</h1>" + filters
            + html.table(["#", "Sana", "Manba", "Sarlavha", "Imp", "Teglar"], table_rows)
        )
        return HTMLResponse(html.page("Yangiliklar", body, active="/items"))

    @app.get("/items/{item_id}", response_class=HTMLResponse)
    async def item_detail(request: Request, item_id: int, msg: str = "") -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            item = session.get(Item, item_id)
            if item is None:
                return HTMLResponse(html.page("404", "<h1>Topilmadi</h1>"), status_code=404)
            enr = session.get(ItemEnrichment, item_id)
            source_name = item.source.name
            body = _item_detail(item, enr, source_name, msg)
        return HTMLResponse(html.page("Item", body, active="/items"))

    @app.post("/items/{item_id}/reenrich")
    async def item_reenrich(request: Request, item_id: int) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            enr = session.get(ItemEnrichment, item_id)
            if enr is not None:
                # Dropping the enrichment returns the item to the pending set; the
                # next run (or the Run button) scores it again from current text.
                session.delete(enr)
        return RedirectResponse(f"/items/{item_id}?msg=" + _q("Qayta baholashga qo'yildi"), status_code=303)

    # ---- agent ---------------------------------------------------------------

    @app.get("/agent", response_class=HTMLResponse)
    async def agent_stats(request: Request) -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        today = datetime.now(UTC).date()
        with session_scope() as session:
            enabled = list(
                session.scalars(
                    select(User).where(User.agent_enabled.is_(True)).order_by(User.username)
                )
            )
            today_total = session.scalar(
                select(func.coalesce(func.sum(AgentUsage.count), 0)).where(AgentUsage.day == today)
            ) or 0
            all_total = session.scalar(
                select(func.coalesce(func.sum(AgentUsage.count), 0))
            ) or 0
            cached = session.scalar(select(func.count()).select_from(AgentQueryCache)) or 0
            per_user = []
            for user in enabled:
                row = session.get(AgentUsage, (user.id, today))
                per_user.append(
                    [
                        f"<a href='/users/{user.id}'>{escape(user.username or str(user.telegram_id))}</a>",
                        str(row.count if row else 0),
                        str(settings.agent_daily_budget),
                    ]
                )

        cfg = get_settings()
        cards = (
            f"<div class='card'><div class='stat'>{len(enabled)}<br><small>agent yoqilgan</small></div></div>"
            f"<div class='card'><div class='stat'>{today_total}<br><small>bugungi savol</small></div></div>"
            f"<div class='card'><div class='stat'>{all_total}<br><small>jami savol</small></div></div>"
            f"<div class='card'><div class='stat'>{cached}<br><small>keshdagi javob</small></div></div>"
        )
        conf = (
            "<div class='card'><h2>Sozlama</h2>"
            f"Model: <b>{escape(cfg.agent_model)}</b><br>"
            f"Kunlik budjet: <b>{cfg.agent_daily_budget}</b><br>"
            f"Chegaralar: {cfg.agent_max_tool_calls} tool · {cfg.agent_max_web_searches} web · "
            f"{cfg.agent_max_fetches} fetch<br>"
            f"Web qidiruv: <b>{'Tavily' if cfg.tavily_api_key else 'sozlanmagan'}</b></div>"
        )
        body = (
            "<h1>Agent</h1>"
            f"<div class='grid'>{cards}</div>{conf}"
            "<h2>Yoqilgan foydalanuvchilar</h2>"
            + html.table(["User", "Bugun", "Budjet"], per_user)
            + "<p class='muted'>Suhbat tarixi: foydalanuvchi sahifasida.</p>"
        )
        return HTMLResponse(html.page("Agent", body, active="/agent"))

    # ---- users ---------------------------------------------------------------

    @app.get("/users", response_class=HTMLResponse)
    async def users_list(request: Request) -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            rows = list(session.scalars(select(User).order_by(User.created_at.desc())))
            table_rows = [_user_row(u) for u in rows]
        body = "<h1>Foydalanuvchilar</h1>" + html.table(
            ["#", "Username", "Rejim", "Vaqt", "Imp", "Mavzu", "Kalit", "Holat"], table_rows
        )
        return HTMLResponse(html.page("Foydalanuvchilar", body, active="/users"))

    @app.get("/users/{user_id}", response_class=HTMLResponse)
    async def user_detail(request: Request, user_id: int, msg: str = "") -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            user = session.get(User, user_id)
            if user is None:
                return HTMLResponse(html.page("404", "<h1>Topilmadi</h1>"), status_code=404)
            topics = {t.tag for t in user.topics}
            keywords = ", ".join(k.keyword for k in user.keywords)
            messages = list(
                session.scalars(
                    select(AgentMessage)
                    .where(AgentMessage.user_id == user.id)
                    .order_by(AgentMessage.id.desc())
                    .limit(20)
                )
            )
            body = _user_form(user, topics, keywords, msg) + _transcript(messages)
        return HTMLResponse(html.page("Foydalanuvchi", body, active="/users"))

    @app.post("/users/{user_id}/update")
    async def user_update(request: Request, user_id: int) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        form = await request.form()
        with session_scope() as session:
            user = session.get(User, user_id)
            if user is None:
                return RedirectResponse("/users", status_code=303)

            mode = str(form.get("digest_mode", user.digest_mode))
            if mode in _DIGEST_MODES:
                user.digest_mode = mode
            lang = str(form.get("lang", user.lang))
            if lang in _LANGS:
                user.lang = lang
            user.digest_hour = _clamp(_int(form.get("digest_hour"), user.digest_hour), 0, 23)
            user.min_importance = _clamp(_int(form.get("min_importance"), user.min_importance), 0, 10)
            tz = str(form.get("timezone", user.timezone)).strip()
            if tz:
                user.timezone = tz
            user.is_active = form.get("is_active") == "on"
            user.agent_enabled = form.get("agent_enabled") == "on"

            # Rebuild the rule sets from the form: the checked topics and the typed
            # keywords replace whatever was there.
            chosen = {str(t) for t in form.getlist("topics")} & TAG_KEYS
            for existing in list(user.topics):
                session.delete(existing)
            session.flush()
            for tag in sorted(chosen):
                session.add(UserTopic(user_id=user.id, tag=tag))

            for existing in list(user.keywords):
                session.delete(existing)
            session.flush()
            for keyword in _parse_keywords(str(form.get("keywords", ""))):
                session.add(UserKeyword(user_id=user.id, keyword=keyword))

        return RedirectResponse(f"/users/{user_id}?msg=" + _q("Saqlandi"), status_code=303)


    # ---- watches -------------------------------------------------------------
    # Static paths before /watches/{watch_id}, which would otherwise swallow them.

    @app.get("/watches", response_class=HTMLResponse)
    async def watches_list(request: Request, msg: str = "") -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            table_rows = [_watch_row(w, day, total) for w, day, total in watch_rows(session)]
        flash = f"<p class='flash'>{escape(msg)}</p>" if msg else ""
        body = (
            f"<h1>Watch'lar</h1>{flash}"
            "<p><a href='/watches/new'>+ Yangi watch</a> · <a href='/watches/history'>Tarix</a>"
            " · <a href='/watches/test'>Modellarni solishtirish</a></p>"
            + html.table(
                ["", "Nomi", "Manba", "Oraliq", "Oxirgi tekshiruv", "24s", "Jami", "Xato", "Amal"],
                table_rows,
            )
        )
        return HTMLResponse(html.page("Watch'lar", body, active="/watches"))

    @app.get("/watches/history", response_class=HTMLResponse)
    async def watches_history(
        request: Request, watch: int = 0, v: str = "", q: str = "", o: int = 0
    ) -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        o, q = max(0, o), q.strip()
        with session_scope() as session:
            rows, total = history(session, watch, v, q, _HISTORY_PAGE, o)
            names = dict(session.execute(select(Watch.id, Watch.name).order_by(Watch.name)).all())
            back = "/watches/history?" + urlencode({"watch": watch, "v": v, "q": q, "o": o})
            cards = "".join(_watch_card(r, names.get(r.watch_id, "?"), back) for r in rows)

        filters = (
            "<form method='get' action='/watches/history' class='row'>"
            + _select("watch", [(0, "— hamma watch —")] + list(names.items()), watch)
            + _select("v", [("", "— hamma hukm —")] + [(k, f"{i} {k}") for k, i in VERDICT.items()], v)
            + f"<input name='q' value='{escape(q)}' placeholder='qidiruv'><button>Ko'rsat</button></form>"
        )
        args = {"watch": watch, "v": v, "q": q}
        nav = []
        if o:
            nav.append(f"<a href='?{escape(urlencode({**args, 'o': max(0, o - _HISTORY_PAGE)}))}'>◀ oldingi</a>")
        if o + _HISTORY_PAGE < total:
            nav.append(f"<a href='?{escape(urlencode({**args, 'o': o + _HISTORY_PAGE}))}'>keyingi ▶</a>")
        body = (
            f"<h1>Watch tarixi</h1>{filters}<p class='muted'>{total} ta</p>"
            + (cards or "<p class='muted'>Hech narsa topilmadi.</p>")
            + f"<p>{' · '.join(nav)}</p>"
        )
        return HTMLResponse(html.page("Watch tarixi", body, active="/watches"))

    @app.get("/watches/new", response_class=HTMLResponse)
    async def watches_new(request: Request) -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        return HTMLResponse(html.page("Yangi watch", _watch_form(0, "Yangi watch", _WATCH_TEMPLATE), active="/watches"))

    @app.post("/watches/vote")
    async def watches_vote(
        request: Request, watch_id: int = Form(...), key: str = Form(...), value: int = Form(...),
        back: str = Form("/watches/history"),
    ) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            vote(session, watch_id, key_digest(key), 1 if value > 0 else -1)
        # Only back into the history page: a form field must not become an open redirect.
        return RedirectResponse(back if back.startswith("/watches/history") else "/watches/history", status_code=303)

    @app.get("/watches/test", response_class=HTMLResponse)
    async def watches_test(request: Request, watch: int = 0, models: str = "") -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            names = dict(session.execute(select(Watch.id, Watch.name).order_by(Watch.name)).all())
            w = session.get(Watch, watch) if watch else None
            cfg = w.config if w else {}
            rows = ai.sample(session, w.id) if w else []
        chosen = models.split() or (cfg.get("ai") or {}).get("models") or ai.default_models()
        form = (
            "<form method='get' action='/watches/test' class='row'>"
            + _select("watch", [(0, "— watch —")] + list(names.items()), watch)
            + f"<input name='models' value='{escape(' '.join(chosen))}' size='60' "
            "placeholder='gemini/gemini-3.1-flash-lite groq/llama-3.3-70b-versatile'>"
            "<button>Solishtir</button></form>"
            "<p class='muted'>Oxirgi 10 ta element har bir model bilan alohida baholanadi (zanjirsiz).</p>"
        )
        result = ""
        if w is not None:
            if not (cfg.get("ai") and rows):
                result = "<p class='flash'>Bu watch'da ai.prompt yoki element yo'q.</p>"
            else:
                outcome = await run_in_threadpool(ai.compare, cfg["ai"]["prompt"], rows, chosen)
                result = _compare_table(rows, outcome)
        body = f"<p><a href='/watches'>← ro'yxat</a></p><h1>Modellarni solishtirish</h1>{form}{result}"
        return HTMLResponse(html.page("Modellarni solishtirish", body, active="/watches"))

    @app.post("/watches/save", response_class=HTMLResponse)
    async def watches_save(request: Request, watch_id: int = Form(0), toml: str = Form("")):
        if guard := _guarded(request):
            return guard
        text = toml.replace("\r\n", "\n")
        try:
            cfg = tomllib.loads(text)
            with session_scope() as session:
                watch = session.get(Watch, watch_id) if watch_id else None
                if watch_id and watch is None:
                    raise ValueError("watch topilmadi (o'chirilgan bo'lishi mumkin)")
                name = save_watch(session, cfg, watch).name
        except ValueError as exc:  # tomllib.TOMLDecodeError is a ValueError too
            title = "Yangi watch" if not watch_id else "Watch"
            form = _watch_form(watch_id, title, text, str(exc))
            return HTMLResponse(html.page(title, form, active="/watches"), status_code=400)
        msg = f"Saqlandi: {name}. 1 daqiqa ichida tekshiriladi."
        return RedirectResponse("/watches?msg=" + _q(msg), status_code=303)

    @app.get("/watches/{watch_id}", response_class=HTMLResponse)
    async def watches_edit(request: Request, watch_id: int) -> HTMLResponse:
        if guard := _guarded(request):
            return guard
        with session_scope() as session:
            watch = session.get(Watch, watch_id)
            if watch is None:
                return HTMLResponse(html.page("404", "<h1>Topilmadi</h1>"), status_code=404)
            form = _watch_form(watch.id, watch.name, to_toml(watch.config))
        return HTMLResponse(html.page(watch.name, form, active="/watches"))

    @app.post("/watches/{watch_id}/toggle")
    async def watches_toggle(request: Request, watch_id: int) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        msg = "Topilmadi"
        with session_scope() as session:
            watch = session.get(Watch, watch_id)
            if watch is not None:
                watch.enabled = not watch.enabled
                if watch.enabled:
                    watch.next_run_at = datetime.now(UTC)
                msg = f"{watch.name}: " + ("yoqildi" if watch.enabled else "to'xtatildi")
        return RedirectResponse("/watches?msg=" + _q(msg), status_code=303)

    @app.post("/watches/{watch_id}/check")
    async def watches_check(request: Request, watch_id: int) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        msg = "Topilmadi"
        with session_scope() as session:
            watch = session.get(Watch, watch_id)
            if watch is not None:
                # The panel is another process: the bot's watches job picks this up within a minute.
                watch.next_run_at = datetime.now(UTC)
                msg = f"{watch.name}: 1 daqiqa ichida tekshiriladi"
        return RedirectResponse("/watches?msg=" + _q(msg), status_code=303)

    @app.post("/watches/{watch_id}/delete")
    async def watches_delete(request: Request, watch_id: int, yes: str = Form("")) -> RedirectResponse:
        if guard := _guarded(request):
            return guard
        if not yes:
            return RedirectResponse(f"/watches/{watch_id}", status_code=303)
        msg = "Topilmadi"
        with session_scope() as session:
            watch = session.get(Watch, watch_id)
            if watch is not None:
                msg = f"O'chirildi: {watch.name}"
                delete_watch(session, watch)
        return RedirectResponse("/watches?msg=" + _q(msg), status_code=303)

    return app


# --- small helpers ------------------------------------------------------------


def _q(text: str) -> str:
    from urllib.parse import quote

    return quote(text)


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_keywords(raw: str) -> list[str]:
    seen: list[str] = []
    for part in raw.replace("\n", ",").split(","):
        keyword = part.strip().lower()[:32]
        if keyword and keyword not in seen:
            seen.append(keyword)
        if len(seen) >= 20:
            break
    return seen


def _select(name: str, options, current) -> str:
    opts = "".join(
        f"<option value='{escape(str(value))}'{' selected' if value == current else ''}>"
        f"{escape(str(label))}</option>"
        for value, label in options
    )
    return f"<select name='{escape(name)}'>{opts}</select>"


def _fmt(when, default: str = "—") -> str:
    if when is None:
        return default
    return as_utc(when).strftime("%m-%d %H:%M")


def _source_row(source: Source, count: int) -> list[str]:
    status = "✅" if source.enabled else "⏸"
    fields = (
        "<span class='muted'>kodda</span>"
        if source.name in _IN_CODE
        else f"<input name='url' value='{escape(source.url)}' size='28'>"
        f"<input name='trust_tier' type='number' min='1' max='3' value='{source.trust_tier}' size='2'>"
    )
    edit = (
        f"<form method='post' action='/sources/{source.id}/update' class='row' style='gap:.3rem'>"
        f"{fields}"
        f"<label style='display:inline;margin:0'><input type='checkbox' name='enabled'"
        f"{' checked' if source.enabled else ''}> on</label>"
        "<button class='ghost'>Saqla</button></form>"
        f"<form method='post' action='/sources/{source.id}/delete' class='inline'>"
        "<button class='danger'>O'chir</button></form>"
    )
    return [
        escape(source.name),
        str(source.trust_tier),
        f"<span class='muted'>{escape(source.url)}</span>",
        str(count),
        status,
        edit,
    ]


def _item_row(item: Item, enr: ItemEnrichment | None) -> list[str]:
    imp = str(enr.importance) if enr else "—"
    tags = " ".join(f"<span class='tag'>{escape(t)}</span>" for t in (enr.tags if enr else []))
    return [
        str(item.id),
        f"<span class='muted'>{_fmt(item.published_at or item.fetched_at)}</span>",
        escape(item.source.name),
        f"<a href='/items/{item.id}'>{escape(item.title)}</a>",
        imp,
        tags,
    ]


def _item_detail(item: Item, enr: ItemEnrichment | None, source_name: str, msg: str) -> str:
    flash = f"<p class='flash'>{escape(msg)}</p>" if msg else ""
    meta = (
        f"<p class='muted'>{escape(source_name)} · {_fmt(item.published_at or item.fetched_at)}</p>"
        f"<p><a href='{escape(item.url)}' target='_blank'>{escape(item.url)}</a></p>"
    )
    if enr:
        tags = " ".join(f"<span class='tag'>{escape(t)}</span>" for t in enr.tags)
        ents = " ".join(f"<span class='tag'>{escape(e)}</span>" for e in (enr.entities or []))
        enrich = (
            f"<div class='card'><b>Importance:</b> {enr.importance}/10<br>"
            f"<b>Teglar:</b> {tags or '—'}<br><b>Entities:</b> {ents or '—'}<br>"
            f"<b>Summary:</b> {escape(enr.summary)}<br>"
            f"<b>Summary UZ:</b> {escape(enr.summary_uz or '—')}<br>"
            f"<span class='muted'>{escape(enr.model_used)} · {_fmt(enr.enriched_at)}</span></div>"
        )
    else:
        enrich = "<div class='card muted'>Hali baholanmagan.</div>"
    reenrich = (
        f"<form method='post' action='/items/{item.id}/reenrich' class='inline'>"
        "<button class='ghost'>Qayta baholash</button></form>"
    )
    text = escape(item.raw_text) if item.raw_text else "(matn yo'q yoki tozalangan)"
    return (
        f"<p><a href='/items'>← ro'yxat</a></p>{flash}"
        f"<h1>{escape(item.title)}</h1>{meta}{enrich}{reenrich}"
        f"<h2>To'liq matn</h2><pre>{text}</pre>"
    )


def _transcript(messages) -> str:
    """Recent agent exchanges for one user, newest first."""
    if not messages:
        return "<h2>Agent suhbati</h2><p class='muted'>Hali yozishma yo'q.</p>"
    rows = "".join(
        f"<div class='card'><span class='muted'>{_fmt(m.created_at)} · {escape(m.role)}</span>"
        f"<br>{escape(m.content)}</div>"
        for m in messages
    )
    return f"<h2>Agent suhbati</h2>{rows}"


def _user_row(user: User) -> list[str]:
    status = "✅" if user.is_active else "⏸"
    return [
        f"<a href='/users/{user.id}'>{user.id}</a>",
        escape(user.username or "—"),
        escape(user.digest_mode),
        f"{user.digest_hour:02d}:00 {escape(user.timezone)}",
        str(user.min_importance),
        str(len(user.topics)),
        str(len(user.keywords)),
        status,
    ]


def _user_form(user: User, topics: set[str], keywords: str, msg: str) -> str:
    flash = f"<p class='flash'>{escape(msg)}</p>" if msg else ""
    topic_boxes = "".join(
        "<label style='display:inline-block;margin:.2rem .6rem .2rem 0'>"
        f"<input type='checkbox' name='topics' value='{escape(tag.key)}'"
        f"{' checked' if tag.key in topics else ''}> {escape(tag.label_uz)}</label>"
        for tag in TAGS
    )
    modes = _select("digest_mode", [(m, m) for m in _DIGEST_MODES], user.digest_mode)
    langs = _select("lang", [(m, m) for m in _LANGS], user.lang)
    return (
        f"<p><a href='/users'>← ro'yxat</a></p>{flash}"
        f"<h1>@{escape(user.username or str(user.telegram_id))}</h1>"
        f"<p class='muted'>telegram id {user.telegram_id} · a'zo bo'ldi {_fmt(user.created_at)}"
        f" · oxirgi yig'ma {_fmt(user.last_digest_at)}</p>"
        f"<form method='post' action='/users/{user.id}/update'>"
        "<div class='row'>"
        f"<div><label>Rejim</label>{modes}</div>"
        f"<div><label>Til</label>{langs}</div>"
        f"<div><label>Soat</label><input name='digest_hour' type='number' min='0' max='23' value='{user.digest_hour}' size='2'></div>"
        f"<div><label>Mintaqa</label><input name='timezone' value='{escape(user.timezone)}'></div>"
        f"<div><label>Min importance</label><input name='min_importance' type='number' min='0' max='10' value='{user.min_importance}' size='2'></div>"
        "<div><label>Faol</label><input type='checkbox' name='is_active'"
        f"{' checked' if user.is_active else ''}></div>"
        "<div><label>Agent (/ask)</label><input type='checkbox' name='agent_enabled'"
        f"{' checked' if user.agent_enabled else ''}></div>"
        "</div>"
        f"<label>Mavzular (qoidalar)</label><div>{topic_boxes}</div>"
        f"<label>Kalit so'zlar</label><input name='keywords' size='50' value='{escape(keywords)}'>"
        "<div style='margin-top:.8rem'><button>Saqlash</button></div></form>"
    )


# --- watches --------------------------------------------------------------------

_WATCH_TEMPLATE = """name = "yangi-watch"
source = "olx"
# olx.uz'da qidiruv va filtrlarni tanlang, brauzerdagi manzilni shu yerga qo'ying
url = "https://www.olx.uz/elektronika/kompyutery/noutbuki/q-macbook/"
every = "20m"
# include_any = ["m1", "m2"]
# exclude_any = ["ремонт", "запчаст"]
# price_max = 700
# currency = "USD"
# ai.prompt = '''
# M1 yoki M2, 16 GB, ekrani butun. Ta'mirlangan bo'lsa, mos emas.
# '''
# ai.models = ["gemini/gemini-3.1-flash-lite", "groq/llama-3.3-70b-versatile"]
"""

_WATCH_EXAMPLES = {
    "RSS": """name = "hn-claude"
source = "rss"
url = "https://hnrss.org/newest?q=claude"
every = "30m"
icon = "📰"
""",
    "Telegram kanal": """name = "kanal-noutbuk"
source = "telegram"
channels = ["kanal_nomi", "boshqa_kanal"]   # ochiq kanallar, t.me/kanal_nomi
every = "15m"
icon = "💻"
include_any = ["noutbuk", "ноутбук", "macbook"]
ai.prompt = "RAM kamida 16 GB, narx $500 gacha, Toshkentda"
""",
    "JSON API (bilet, change)": """name = "avtobus-samarqand"
source = "http_json"
mode = "change"     # holati (bo'sh joy) o'zgarsa xabar
# DevTools → Network: sahifa ma'lumotni olayotgan so'rov
url = "https://example.uz/api/trips"
method = "POST"
body = { from = "1", to = "2", date = "2026-12-30" }
items = "data.trips"
fields = { id = "id", title = "departure", price = "price", state = "free_seats" }
state_min = 1       # 0 joyli reyslar jim
every = "10m"
icon = "🚌"
""",
    "Sahifa: yangi havolalar": """name = "universitet-yangilik"
source = "web"
url = "https://example.uz/news"
scope = "//main"    # DevTools → Copy XPath; berilmasa butun sahifa
every = "6h"
ai.prompt = "Faqat magistratura qabuli yoki grant haqidagi yangiliklar"
""",
    "Sahifa: o'zgarish": """name = "qabul-sahifasi"
source = "web"
mode = "change"     # sahifa matni o'zgarsa, qo'shilgan qatorlar keladi
url = "https://example.uz/admission"
scope = "//main"
ignore = '\\d{1,2}:\\d{2}'   # har safar o'zgaradigan soat hisobga olinmaydi
every = "1h"
""",
}

_WATCH_KEYS = (
    ("name", "nomi: kichik lotin harflar, raqam, - va _ (40 belgigacha)"),
    ("source", "manba: olx, rss, telegram, http_json, web"),
    ("mode", '"new" (standart): yangi element; "change": element holati o\'zgarsa (baseline yo\'q)'),
    ("url", "olx: qidiruv sahifasi; rss: RSS/Atom; http_json: API manzili; web: sahifa"),
    ("params", "olx API parametrlari to'g'ridan-to'g'ri, masalan { category_id = 1147, city_id = 4 }"),
    ("channels", "telegram: ochiq kanallar nomi, masalan [\"kanal1\", \"kanal2\"]"),
    ("method, headers, body", "http_json: GET/POST, sarlavhalar jadvali, POST uchun JSON jadval"),
    ("items", 'http_json: ro\'yxat turgan yo\'l, masalan "data.trips" (ildiz bo\'lsa "")'),
    ("fields", "http_json: id (shart), title, text, url, price, currency, state, image — "
               "har biri JSON ichidagi yo'l"),
    ("scope", "web: sahifaning kerakli qismi, XPath (masalan //main yoki //div[@id='news'])"),
    ("ignore", "web: regex; new — mos havolalar tashlanadi, change — mos matn hisobga olinmaydi"),
    ("every", "tekshirish oralig'i: 20m, 1h, 1d (olx kamida 10m, qolganlari kamida 5m)"),
    ("include_all", "hamma so'z bo'lishi kerak (sarlavha, matn va holat ichidan)"),
    ("include_any", "kamida bitta so'z bo'lishi kerak"),
    ("exclude_any", "bitta so'z bo'lsa ham tashlanadi"),
    ("price_min, price_max", "narx chegarasi"),
    ("currency", "narx chegarasi valyutasi: USD yoki UZS"),
    ("state_min", "holat son bo'lsa, eng kami (masalan bo'sh joy ≥ 1)"),
    ("icon", 'xabardagi belgi, masalan "🏠"'),
    ("ai.prompt", "nima qidirilayotgani oddiy tilda; qoidadan o'tganlarni AI ✅/❓/❌ qiladi"),
    ("ai.models", "modellar zanjiri: gemini/, groq/, openrouter/, deepseek/, mistral/ + model nomi; "
                  "berilmasa Gemini → Groq"),
)


def _safe_url(url: str | None) -> str:
    return url if (url or "").startswith(("http://", "https://")) else "#"


def _watch_row(w: Watch, day: int, total: int) -> list[str]:
    err = f"<span style='color:#c23b3b'>⚠️ {escape(short(w.last_error, 60))}</span>" if w.fail_count else ""
    toggle = (
        f"<form method='post' action='/watches/{w.id}/toggle' class='inline'>"
        f"<button class='ghost' title='yoq/to‘xtat'>{'⏸' if w.enabled else '▶️'}</button></form>"
    )
    check = (
        f"<form method='post' action='/watches/{w.id}/check' class='inline'>"
        "<button class='ghost' title='hozir tekshir'>🔍</button></form>"
        if w.enabled else ""
    )
    return [
        "▶️" if w.enabled else "⏸",
        f"<a href='/watches/{w.id}'>{escape(w.name)}</a>",
        escape(str(w.config.get("source", ""))),
        escape(str(w.config.get("every", ""))),
        f"<span class='muted'>{_fmt(w.last_run)}</span>",
        str(day),
        str(total),
        err,
        f"{toggle} {check} <a href='/watches/history?watch={w.id}' title='tarix'>📜</a>",
    ]


def _watch_form(watch_id: int, title: str, text: str, err: str = "") -> str:
    error = f"<p class='flash' style='background:#f7e3e3'>{escape(err)}</p>" if err else ""
    keys = "".join(f"<tr><td><code>{escape(k)}</code></td><td>{escape(d)}</td></tr>" for k, d in _WATCH_KEYS)
    delete = (
        f"<form method='post' action='/watches/{watch_id}/delete' style='margin-top:1.2rem'>"
        "<label style='display:inline'><input type='checkbox' name='yes' required> "
        "tarixi bilan o'chirilsin</label> <button class='danger'>O'chirish</button></form>"
        if watch_id else ""
    )
    return (
        f"<p><a href='/watches'>← ro'yxat</a></p><h1>{escape(title)}</h1>{error}"
        "<form method='post' action='/watches/save'>"
        f"<input type='hidden' name='watch_id' value='{watch_id}'>"
        f"<textarea name='toml' class='code' spellcheck='false'>{escape(text)}</textarea>"
        "<div style='margin-top:.6rem'><button>Saqlash</button></div></form>"
        f"<details><summary>Kalitlar</summary><table>{keys}</table></details>"
        + "".join(f"<details><summary>Namuna: {escape(k)}</summary><pre>{escape(v)}</pre></details>"
                  for k, v in _WATCH_EXAMPLES.items())
        + delete
    )


def _vote_form(r: WatchItem, back: str) -> str:
    buttons = "".join(
        f"<button name='value' value='{v}' class='{'' if r.vote == v else 'ghost'}'>{icon}</button>"
        for v, icon in ((1, "👍"), (-1, "👎"))
    )
    return (
        "<form method='post' action='/watches/vote' class='inline'>"
        f"<input type='hidden' name='watch_id' value='{r.watch_id}'>"
        f"<input type='hidden' name='key' value='{escape(r.key)}'>"
        f"<input type='hidden' name='back' value='{escape(back)}'>{buttons}</form>"
    )


def _compare_table(rows, outcome) -> str:
    head = "".join(
        f"<th>{escape(name)}<br><span class='muted'>{secs:.1f}s</span></th>" for name, _, secs in outcome
    )
    body = ""
    for i, r in enumerate(rows):
        cells = ""
        for _, res, _ in outcome:
            if isinstance(res, str):
                cells += f"<td class='muted'>✗ {escape(short(res, 80))}</td>"
            elif (v := res.get(i)) is None:
                cells += "<td class='muted'>—</td>"
            else:
                cells += f"<td>{VERDICT.get(v.verdict, '')} {escape(v.reason)}</td>"
        body += f"<tr><td>{escape(short(r.title, 80))}</td>{cells}</tr>"
    return f"<table><tr><th>Element</th>{head}</tr>{body}</table>"


def _watch_card(r: WatchItem, watch_name: str, back: str = "/watches/history") -> str:
    """Element text and image links come from a third-party site: all escaped, links http(s) only."""
    url = escape(_safe_url(r.url))
    pics = "".join(
        f"<a href='{url}' target='_blank' rel='noreferrer'><img src='{escape(_safe_url(u))}' "
        "loading='lazy' referrerpolicy='no-referrer' alt=''></a>"
        for u in (r.images or [])[:3]
    )
    reason = f"<div>💬 {escape(r.reason)}</div>" if r.reason else ""
    state = f"<div>{escape(state_line(r.prev_state, r.state))}</div>" if r.state or r.prev_state else ""
    sent = " · 📨 yuborilgan" if r.notified_at else ""
    model = f" · 🤖 {escape(r.model)}" if r.model else ""
    return (
        f"<div class='card wi'><div class='pics'>{pics}</div><div>"
        f"<div>{VERDICT.get(r.verdict, '')} <a href='{url}' target='_blank' rel='noreferrer'>"
        f"<b>{escape(r.title or '')}</b></a> {escape(fprice(r.price, r.currency))}</div>"
        f"<div class='muted'>{escape(watch_name)} · {_fmt(r.first_seen)}{sent}{model}</div>"
        f"<div>{escape(short(r.text, 300))}</div>{state}{reason}<div>{_vote_form(r, back)}</div></div></div>"
    )
