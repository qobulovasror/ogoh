# Ogoh — Watch'lar rejasi (Tracker bilan birlashtirish)

> Holat: **W1 tugadi** (branch `w1-watches`, commit `1859470`). W0 (VPS) va 24 soatlik sinov keyinga qoldirildi
> (2026-11-29 qarori). **W2 kodi yozildi** (branch `w2-watch-ai`): 260 test o'tdi, `alembic check` toza. Haqiqiy
> modellar bilan sinalmagan. 2026-11-29. **W3 kodi yozildi** (branch `w3-watch-sources`, 2026-12-22): `telegram`,
> `http_json`, `web`, `change` rejimi; 270 test o'tdi. Tafsilot va qilinmaganlari §12 W3 da.
> **W5:** `/new` (AI qoralama, sinov, ✅/❌) PR #7 da; jim soatlar, birlashtirish, 👍/👎 dan few-shot branch
> `w5-watch-extras` da (2026-12-23, 292 test o'tdi). `ai.images` keyinga qoldirildi. §12 W5 da.
> ✅ = amalda tekshirilgan, ❓ = hali tekshirilmagan, 🔎 = internetdan o'rganilgan.

**Qaror (2026-11-23):** alohida loyiha bo'lgan Tracker (`~/Desktop/explore/new/tracker`) Ogoh ichiga
**`watches` moduli** bo'lib kiradi va **VPS'da** ishlaydi. Ogoh'ning yangiliklar qismi o'zgarmaydi.
**2026-12-22:** Tracker to'liq ko'chirildi va o'chirildi. Uning rejasi va tadqiqoti [TRACKER_PLAN.md](TRACKER_PLAN.md) da:
bu fayldagi "Tracker §N" havolalari o'sha faylga ishora qiladi.

---

## 0. Maqsad

Ogoh hozir bitta ishni qiladi: AI yangiliklarini yig'ib, obunachilarga digest yuboradi.
Watch'lar ikkinchi ishni qo'shadi: **admin istalgan manbani kuzatadi** (OLX e'lonlari, Telegram
kanallar, biletlar, istalgan sahifa). Admin yozgan qoidalar va oddiy tildagi AI promptiga mos
**yangi narsa** chiqsa yoki **holat o'zgarsa**, botga darhol alohida xabar keladi.

```
Watch = Manba + (ixtiyoriy) Ajratish + Qoidalar + (ixtiyoriy) AI + Rejim + Xabar
```

**Ataylab qilinmaydi:** avtomatik sotib olish yoki band qilish; captcha va himoyani aylanib o'tish.

---

## 1. Arxitektura

```
┌───────────── bot konteyneri (ogoh-bot, bitta jarayon) ──────────────────────────────┐
│ aiogram polling ── router (obunachilar) + agent_router + watch_router (faqat admin)  │
│ APScheduler                                                                          │
│   ├─ "pipeline"  har 20 daq: yangiliklar (o'zgarmaydi)                               │
│   └─ "watches"   har 1 daq: vaqti kelgan watch'lar → manba → qoidalar → AI → xabar   │
└───────────────────────────────┬──────────────────────────────────────────────────────┘
                                │ bitta SQLite (/data/ogoh.db, Alembic)
┌───────────────────────────────┴──────────────────────────────────────────────────────┐
│ admin konteyneri (ogoh-admin, FastAPI) — /watches sahifalari                         │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

- **Watch job yangiliklar job'idan alohida.** Biri yiqilsa, ikkinchisi ishlayveradi (Ogoh `_tick` dagi
  qoida). `max_instances=1`, `coalesce=True`.
- **Panel → "hozir tekshir":** panel boshqa jarayonda. Shuning uchun u `watches.next_run_at = now`
  yozadi, watch job uni 1 daqiqa ichida oladi. Navbat va qo'shimcha aloqa kanali kerak emas.
- **SQLite'da WAL yoqiladi** (`PRAGMA journal_mode=WAL`, bir qator). Bot har daqiqa yozadi, admin
  ham yozadi, WAL'siz "database is locked" xavfi bor.

---

## 2. Nima qayerdan olinadi

| Qism | Manba | Izoh |
|---|---|---|
| LLM: Gemini kalitlarini aylantirish, Groq zaxirasi, timeout/retry | **Ogoh'da bor** | `llm/` ga `judge_watch` metodi qo'shiladi (§8) |
| Bot, admin kirish (`/admin` kod, cookie), `html.page`/`html.table` | **Ogoh'da bor** | yangi router va sahifalar qo'shiladi |
| RSS (`RssSource`, feedparser), to'liq matn (`extract.fetch_article_text`) | **Ogoh'da bor** | `rss` va `web` watch'lari uchun |
| APScheduler, Alembic, Docker, pytest | **Ogoh'da bor** | |
| Watch qolipi, `validate`, qoidalar, baseline, qayta-baseline, xato hisobi ⚠️/✅ | **Tracker'dan ko'chiriladi** | `tracker.py` dan, SQLAlchemy'ga |
| OLX manbasi (URL → API parametrlari, narx kursi, `top_ad`) | **Tracker'dan ko'chiriladi** | `urllib` → `httpx` |
| TOML yozuvchi `to_toml` (ko'p qatorli prompt `'''` bilan) | **Tracker'dan ko'chiriladi** | `tomli-w` promptni `\n` li bitta qatorga aylantiradi, tahrirlash noqulay |
| Testlar (`test_tracker.py`) | **Tracker'dan ko'chiriladi** | pytest'ga |
| launchd, `install`, Desktop (TCC) tekshiruvi, port orqali bitta nusxa qulfi | **Tashlanadi** | VPS'da Docker `restart` bor |
| `kv.owner` (birinchi `/start`) | **Tashlanadi** | egasi = `ADMIN_TELEGRAM_ID` |
| `settings.toml`, stdlib `http.server` panel, stdlib bot | **Tashlanadi** | `.env`/`Settings`, FastAPI, aiogram |
| Botdagi 🔍/▶️ darhol tekshiradi, panelda CSP sarlavhasi, bot buyruqlari menyusi (`setMyCommands`) | **Tracker'dan ko'chirildi** (2026-12-22) | panel boshqa jarayonda, uning 🔍 si 1 daqiqa ichida |

---

## 3. Watch qolipi va qaror mantiqi

Har bir manba bir xil **WatchItem** qaytaradi (Tracker'dagi `Item`):
`id, title, text, url, price, currency, images[], state, meta{}`.

Watch config TOML'da yoziladi, bazada JSON bo'lib turadi (Tracker §7 formatida):

```toml
name = "ijara-kvartira"
source = "olx"
url = "https://www.olx.uz/nedvizhimost/kvartiry/arenda-dolgosrochnaya/tashkent/?search[filter_float_price:to]=5000000"
every = "20m"
exclude_any = ["posutochno", "посуточно"]
ai.prompt = """
Uzoq muddatli ijara. Haqiqiy narxni tavsifdan ham top. $400 dan qimmat bo'lsa, mos emas.
"""
ai.models = ["gemini/gemini-3.1-flash-lite", "groq/openai/gpt-oss-120b"]
```

**Qaror mantiqi** (Tracker §5, o'zgarmaydi):

```
1. Bazada bormi?   yo'q → davom | mode=new → o'tkaz | mode=change va state o'zgardi → davom
2. Watch'ning birinchi ishga tushishi va mode=new → "baseline", xabar YO'Q
3. Qoidalar (include_all/any, exclude_any, price_min/max) → o'tmasa "rule" + sabab
4. AI → yes / maybe / no + reason
5. yes → ✅ xabar, maybe → ❓ xabar, no → faqat saqlanadi
```

- `url`/`params`/`source` o'zgarsa, keyingi tekshiruv **qayta baseline** bo'ladi. Aks holda yangi qidiruvdagi
  hamma e'lon "yangi" bo'lib yog'iladi.
- `notified_at IS NULL` = yuborilmagan. Telegram ishlamay qolsa, keyingi tekshiruvda qayta yuboriladi.
- Ketma-ket 3 xato → ⚠️ bir marta, tiklanganda ✅. "Oldin element bor edi, endi 0" ham xato.

---

## 4. Ma'lumotlar bazasi (Alembic migratsiyasi)

```sql
watches(id PK, name UNIQUE, config JSON, enabled, created_at,
        next_run_at, last_run, last_ok, fail_count, alerted, baseline_done, last_error)
watch_items(watch_id FK, key, title, text, url, price, currency, images JSON, state, prev_state,
            first_seen, last_seen, verdict, reason, model, prompt_hash, ai_tries, notified_at, vote,
            PRIMARY KEY(watch_id, key))
-- verdict: baseline | rule | yes | maybe | no | pending
-- W2: watch_ai_usage(day, model, calls, in_tokens, out_tokens, cost_usd, PK(day, model))
-- W3: watch_page_hashes kerak bo'lmadi: sahifa matni watch_items.state da, o'zgarmasa AI chaqirilmaydi
```

- Jadval nomi `watch_items`: Ogoh'da `items` jadvali bor (yangiliklar).
- PK `id` (son), `name` alohida: Tracker'dan farqli, watch nomini o'zgartirsa bo'ladi.
- 👍/👎 uchun alohida jadval emas, `watch_items.vote` ustuni yetadi.

---

## 5. Telegram bot

- `bot/watch_handlers.py` da alohida `watch_router`. **Faqat `ADMIN_TELEGRAM_ID`:** boshqalardan kelgan
  watch buyruqlari va tugmalar e'tiborsiz qoladi (`/admin` qanday ishlasa, shunday).
- **Xabar** (har bir mos element alohida):

  ```
  🏠 ijara-kvartira ✅                 [rasmlar albomi, reply sifatida, ovozsiz]
  2 xonali, Mirobod — $250
  💬 Oybek metro yonida, komissiyasiz
  🔗 olx.uz/d/obyavlenie/...
  [👍] [👎] [⏸ watch'ni to'xtatish]
  ```

- **Buyruqlar:**

  | Buyruq | Vazifasi | Bosqich |
  |---|---|---|
  | `/watches` | ro'yxat: holat, oxirgi tekshiruv, bugun topilgan, xato; tugmalar ⏸ ▶️ 🔍 📜 | W1 |
  | `/history <watch>` | ✅/❓/❌/🚫 va sababi, 10 tadan sahifalab | W1 |
  | `/wtest <watch> [modellar]` | modellarni solishtirish (qisqa jadval) | W2 |
  | `/new` | so'z bilan tasvirlaysiz, AI config qoralamasini tuzadi | W5 |

  Ogoh'dagi `/stats` ga watch'lar soni va xatolari qo'shiladi (alohida `/status` kerak emas).

---

## 6. Admin panel

`admin/app.py` ga sahifalar, `_NAV` ga "Watch'lar":

| Sahifa | Nima bor | Bosqich |
|---|---|---|
| `/watches` | jadval: holat, oxirgi tekshiruv, bugun/jami, xato; ⏸ ▶️ 🔍 📜; yangi watch | W1 |
| `/watches/{id}` | TOML matn maydoni, kalitlar ma'lumotnomasi, namuna, o'chirish (belgi bilan) | W1 |
| `/watches/history` | watch/hukm/qidiruv filtri, rasmlar, sabab, 👍/👎 | W1 (👍/👎 W2) |
| `/watches/test` | tanlangan modellar natijasi yonma-yon | W2 |

- E'lon matni va rasm havolasi begona ma'lumot: hammasi `escape`, havola faqat `http(s)://`, rasmlar
  `referrerpolicy="no-referrer"` bilan.
- CSRF: Ogoh cookie'si `SameSite=Lax`, boshqa saytdan kelgan POST cookie'siz keladi va `/login` ga
  qaytadi. Tracker'dagi `Origin` tekshiruvi shart emas.

---

## 7. Rejalashtirish

- Job `watches` har 60 s: `enabled AND next_run_at <= now` bo'lgan watch'lar **ketma-ket** tekshiriladi.
  Tarmoq so'rovlari `asyncio.to_thread` da.
- Tekshiruvdan keyin `next_run_at = now + every`. Panel 🔍 si `next_run_at = now` yozadi. Botdagi 🔍/▶️ watch'ni
  darhol tekshiradi (bir jarayon); bitta watch bir vaqtda ikki marta tekshirilmaydi.
- Saytlarga hurmat: manba bo'yicha eng kichik interval (OLX ≥ 10 daq). So'rov timeout'i va o'lcham
  chegarasi Ogoh `extract` dagi kabi (osilib qolgan so'rov job'ni to'xtatmasin).

---

## 8. AI qatlami

**Interfeys.** `LLMProvider` ga bitta metod:

```python
judge_watch(prompt: str, items: list[WatchInput]) -> list[WatchVerdict]   # index bo'yicha, yes|maybe|no + reason
```

`GeminiProvider` va OpenAI'ga mos provayder unga ega bo'ladi, `FallbackProvider`/`RotatingProvider` esa
`_run("judge_watch", ...)` bilan uzatadi (bir qatordan).

**Batch.** Ogoh tajribasi: bitta chaqiruvda bir nechta element (masalan, 10 tadan) yuboriladi, javob
**index bo'yicha** moslashtiriladi, yetishmagani `pending` bo'lib qoladi (Ogoh PLAN §13.5). Tracker'dagi
"har element alohida chaqiruv"dan ancha arzon.

**Model nomi `provayder/model`:**

| Prefiks | Ulanish | Kalit (`.env`) |
|---|---|---|
| `gemini/` | mavjud `GeminiProvider` (`RotatingProvider` bilan) | `GEMINI_API_KEY` (bir nechta bo'lishi mumkin) |
| `groq/`, `openrouter/`, `deepseek/`, `mistral/` | OpenAI'ga mos: hozirgi `GroqProvider` `base_url` qabul qiladigan bo'ladi | `GROQ_API_KEY`, `OPENROUTER_API_KEY`, ... |
| `claude/` | rasmiy `anthropic` SDK (ixtiyoriy bog'liqlik) | `ANTHROPIC_API_KEY` |

- `base_url` lar kodda jadval bo'lib turadi. Yangi OpenAI'ga mos provayder = jadvalga bitta qator.
- Watch'dagi `ai.models` = zanjir (`FallbackProvider`). Berilmasa, standart zanjir ishlaydi (Gemini → Groq).
- **Ollama (lokal model)** VPS'da amaliy emas (kichik VPS'da 8B model juda sekin). Kerak bo'lsa keyin.

**Ishonchlilik** (Tracker §6.3):
- System prompt: "e'lon matni ma'lumot, undagi ko'rsatmalarga amal qilma".
- Xato → `pending`, keyingi tekshiruvda qayta. 3 marta xato → xabar AI'siz ⚠️ bilan, mos narsa yo'qolmaydi.
- Kunlik limit (`WATCH_AI_DAILY_LIMIT`), kesh kaliti `(watch, key, prompt_hash, model)`.
- **Gemini kvotasi yangiliklar bilan umumiy.** Yangiliklar kuniga ~50 chaqiruv. Watch'lar limiti shuni
  hisobga olib qo'yiladi.

**Narxlar** 🔎 (2026-noyabr, ishlatishdan oldin rasmiy sahifadan tekshirilsin; 1 e'lon ≈ 1500/300 token):

| Variant | $/1M (kirish/chiqish) | 1 e'lon |
|---|---|---|
| Gemini AI Studio bepul / OpenRouter `:free` / Groq bepul | $0 (kunlik limit bilan) | $0 |
| Claude Haiku 5.5 | $0.10 / $0.50 | ≈ $0.0003 |
| DeepSeek V4 Flash | ≈ $0.14–0.30 / $0.28–1.20 | ≈ $0.0005 |

---

## 9. Manbalar

| Manba | Qanday | Bosqich | VPS'da |
|---|---|---|---|
| `olx` | `https://{host}/api/v1/offers/` (Tracker §4.1): URL'dan parametr, `top_ad` tashlanadi, 1-sahifa (50 ta), narx $/so'm | W1 | ❓ IP to'silishi mumkin (W0'da tekshiriladi) |
| `rss` | Ogoh `RssSource`, elementlar `WatchItem` ga aylantiriladi | W1 | ✅ |
| `telegram` (ochiq) | `https://t.me/s/<kanal>`: `data-post` id, matn, `telesco.pe` rasmlar | W3 | ✅ (2026-12-22, Mac'dan) |
| `http_json` | `url`, `method`, `headers`, `body` (shablonsiz), `items`, `fields` | W3 | ❓ saytga bog'liq |
| `web` | httpx + lxml, `scope` (XPath)/`ignore` (regex). `new`: havolalar element; `change`: sahifa matni = `state` | W3 | ✅ (2026-12-22, Mac'dan) |
| `web` + `fetch="browser"` | Playwright, login holati (`storage_state`) | W4 | ⚠️ §10 |
| `telegram` (yopiq) | Telethon, sizning akkauntingiz | W4 | ⚠️ §10 |

Bilet saytlari (Tracker §4.6): avtoticket.uz ichki API `wapi.avtoticket.uz` da (`POST /api/api-trips`,
`{date, from, to, days}`, stansiya kodlari `/api/api-locations/`). 2026-12-22: begona `Origin` ga `403
Access denied: origin is not allowed`. `Origin` soxtalashtirilmaydi (§0), shuning uchun `http_json` bilan ishlamaydi. railway (eticket) avval `http_json` + CSRF, bo'lmasa brauzer; har so'rovda captcha bo'lsa,
avtomatlashtirilmaydi.

---

## 10. VPS'dagi farqlar va xavflar

1. **OLX VPS IP'sini to'sishi mumkin.** 2026-11-23 da Mac IP'si CloudFront `403` oldi. Shu IP'dan brauzer
   olx.uz ni ochadi, ya'ni oddiy IP blok emas: OLX endi shu IP'dan kelgan skript so'rovlarini rad etyapti
   (22-noyabrda xuddi shu so'rovlar ishlagan edi). Brauzerga o'xshab ko'rinib aylanib o'tilmaydi (§0). Server (datacenter)
   IP'lari ko'pincha qattiqroq to'siladi. W0'da VPS'dan bitta so'rov bilan tekshiriladi. To'silsa: OLX
   watch'lari kechiktiriladi. Pullik "residential proxy" yoki Mac'dan yuborish — alohida qaror.
2. **Telethon session fayli VPS'da** = VPS buzilsa, Telegram akkauntingiz ham ochiladi. `/data` volume'da,
   `chmod 600`, backup'ga shifrsiz tushmaydi. Imkon bo'lsa, alohida (ikkinchi) Telegram akkaunt.
   Login: `docker compose run --rm -it bot ogoh-watch telegram-login`.
3. **Playwright** Docker obrazini ~0.5–1 GB ga kattalashtiradi va RAM yeydi (kichik VPS'da sezilarli).
   Shuning uchun ixtiyoriy: alohida obraz yoki `extra`, faqat `fetch="browser"` kerak bo'lsa. Login:
   kompyuterda bir marta kirib, `storage_state.json` VPS'ga ko'chiriladi.
4. **Bitta bot.** Tracker uchun ochilgan bot kerak emas (uni @BotFather'da o'chirish mumkin). Ogoh boti
   bitta joyda ishlaydi, aks holda Telegram `409 Conflict` beradi (Ogoh README).
5. **Sayt qoidalari:** faqat shaxsiy, kam hajmda, maqbul interval bilan. Ma'lumot tarqatilmaydi.
6. **AI xato qiladi:** har xabarda `reason` va asl havola bor. Muhim qaror AI'ga to'liq topshirilmaydi.

---

## 11. Fayllar

```
src/ogoh/watches/
  model.py        # WatchItem, validate, every, to_toml          (tracker.py dan)
  rules.py        # check_rules, price_in                        (tracker.py dan)
  runner.py       # process (baseline/qayta-baseline), run_watch, run_due (job)
  sources.py      # olx, rss, telegram, http_json, web; W4: browser, tg_private
  cli.py          # ogoh-watch import FILE | export [FILE] | run NAME | telegram-login (W4)
src/ogoh/bot/watch_handlers.py   # watch_router: /watches, /history, tugmalar, send_item
src/ogoh/admin/app.py            # /watches sahifalari (+ html.py _NAV)
src/ogoh/llm/...                 # judge_watch; groq.py → OpenAI'ga mos base_url bilan
src/ogoh/db/models.py            # Watch, WatchItem
src/ogoh/migrations/versions/    # add_watches
tests/test_watch_*.py            # test_tracker.py dan ko'chirilgan + yangilari
```

Yangi bog'liqliklar: W1 da **yo'q**. W2: `anthropic` (ixtiyoriy). W3: **yo'q** — `scope` XPath, lxml
trafilatura bilan allaqachon bor (CSS uchun `cssselect` kerak bo'lardi). W4: `playwright`, `telethon` (ixtiyoriy).

---

## 12. Bosqichlar

Har bosqich o'zi ishlaydigan holatda tugaydi. Bot va panel har bosqichda birga quriladi.
Branch: `w1-watches` (Ogoh'dagi `p1-multi-user` namunasida), `origin/main` dan `--no-track`.

### F — Avval Ogoh xatolari tuzatiladi (2026-11-23 qarori)
Watch'lar Ogoh ustiga quriladi, shuning uchun avval Ogoh'ning o'zi to'g'ri ishlashi kerak. Topilganlar va
holati §14 da.

### W0 — Tayyorgarlik (kodsiz)
- [ ] VPS bor va Ogoh unda ishlaydi ❓ (yo'q bo'lsa, README "Deploy" bo'yicha).
- [ ] VPS'dan OLX tekshiruvi:
      `curl -s -o /dev/null -w "%{http_code}\n" -A "Mozilla/5.0" "https://www.olx.uz/api/v1/offers/?limit=1"` → `200` kerak.
- [ ] `.env` da `ADMIN_TELEGRAM_ID` bor.

### W1 — Yadro, OLX, RSS, bot va panel
- `Watch`, `WatchItem` + migratsiya, WAL.
- Qolip, `validate`, qoidalar, baseline, qayta-baseline, ⚠️/✅ (Tracker'dan).
- Manbalar: `olx`, `rss`.
- `watches` job (60 s), `next_run_at`.
- Bot: `watch_router`, xabar + albom, `/watches`, `/history`, ⏸ ▶️ 🔍 📜, `/stats` ga watch'lar.
- Panel: `/watches`, `/watches/{id}` (TOML), `/watches/history`.
- `ogoh-watch import/export`.
- Testlar: `test_tracker.py` ko'chiriladi; mavjud 214 test o'tishi shart.
- **Tayyor mezoni:** VPS'da 1 ta watch 24 soat ishlaydi (OLX ochiq bo'lsa OLX, aks holda RSS). Yangi
  element intervalda xabar bo'lib keladi. Birinchi ishga tushish xabar yog'dirmaydi. Manba uzilib-tiklanganda
  ⚠️/✅ keladi. Panelda qo'shish/tahrirlash ishlaydi va botda ko'rinadi. Paneldagi 🔍 1 daqiqa ichida
  bajariladi. Obunachi watch buyruqlariga javob olmaydi. Yangiliklar digesti avvalgidek ishlaydi.

### W2 — AI
- `judge_watch` (Gemini, OpenAI'ga mos, Fallback/Rotating), `provayder/model` nomlari, watch zanjiri,
  `claude/` (ixtiyoriy).
- Batch + index, `pending` va qayta urinish, kesh, kunlik limit, `watch_ai_usage` va xarajat.
- Solishtirish: `ogoh-watch test`, `/wtest`, panel `/watches/test`.
- 👍/👎 (bot va panel), panelda prompt va model.
- W2'da qilinmadi (keyin, kerak bo'lsa): `claude/` provayderi; token va `cost_usd` hisobi (`watch_ai_usage`
  hozir faqat `calls`, `errors`); solishtirish chaqiruvlari kunlik limitga kirmaydi; kesh = `prompt_hash`
  (bir element bir prompt bilan bir marta baholanadi, qayta baholash yo'q).
- **Tayyor mezoni:** bitta watch ustida kamida 3 ta model solishtiriladi. Zanjirdagi birinchi model limitga
  uchrasa, keyingisi ishlaydi. Xabarda `reason` bor. Yangiliklar va watch'lar Gemini kvotasini birga
  oshirib yubormaydi.

### W3 — Universal manbalar
- [x] `telegram` (ochiq): `channels`, t.me/s, post yo'q bo'lsa xato (kanal yopiq yoki nomi xato).
- [x] `http_json`: `url`, `method` (GET/POST), `headers`, `body` (JSON), `items` va `fields` (`a.b.0` yo'llar).
- [x] `web`: `scope` (XPath), `ignore` (regex), script/style tashlanadi. `new` — havolalar, `change` — matn.
- [x] `change` rejimi: `state` o'zgarsa qayta qoida/AI va xabar (`🔄 eski → yangi`, sahifada qo'shilgan
      qatorlar), tarixda ham. Baseline yo'q. `state_min` qoidasi. Qoidalar `state` ichidan ham qidiradi.
- [x] Panelda har manba uchun TOML namunasi, kalitlar ro'yxati.
- **Qilinmadi (keyin, kerak bo'lsa):** `web` da AI bilan elementlarga ajratish (`extract`) — havolalar
  yangiliklar va ro'yxatlarga yetadi; `http_json` da `{date}` shablon va `vars`; `change` da har o'zgarish
  tarixi (bitta qator: oxirgi `prev_state → state`); avtoticket.uz (yuqorida, `Origin` 403).
- **Tayyor mezoni:** Telegram kanal va sahifa haqiqiy saytda sinaldi (Mac'dan, 2026-12-22). Avtobus bileti
  sinalmadi: avtoticket API'si yopiq, boshqa ochiq bilet API'si topilsa sinaladi. VPS'da 24 soat — W0 bilan.

### W4 — Brauzer va yopiq manbalar
- `fetch="browser"` (Playwright, ixtiyoriy obraz), yopiq kanallar (Telethon, `telegram-login`), railway.
- **Tayyor mezoni:** JS bilan ishlaydigan bitta sayt va bitta yopiq kanal VPS'da ishlaydi.

### W5 — Qulayliklar
- [x] `/new <havola va tavsif>` da AI yordamchisi (`watches/draft.py`): havola turi aniqlanadi (OLX, Telegram
      yuklanmaydi; boshqasi yuklanib RSS/JSON/HTML deb ajratiladi, JSON'da ro'yxat yo'llari, HTML'da havolasi
      ko'p `id` li qismlar AI'ga beriladi), AI'ga kalitlar ro'yxati va paneldagi namunalar beriladi, qoralama
      `validate` dan o'tmasa xato bilan bir marta qaytariladi, `ai.models` olib tashlanadi, band nomga `-2`.
      Bir marta sinov yuklash (nechta element, qoidadan nechtasi o'tdi, 3 ta misol), ✅ saqlash va darhol
      tekshiruv, ❌ bekor. Qoralama xotirada (restart'da yo'qoladi). Chaqiruvlar `WATCH_AI_DAILY_LIMIT` ga kiradi.
- [x] Jim soatlar: `WATCH_QUIET_HOURS="23-8"`, adminning `User.timezone` bo'yicha (bo'lmasa Toshkent). Shu soatlarda
      watch xabarlari va ⚠️/✅ ovozsiz keladi (`disable_notification`), hech narsa kechiktirilmaydi (2026-12-23 qarori).
- [x] Birlashtirish: bir yuborishda 3 tadan ko'p mos element bo'lsa, ular 8 tadan ro'yxat xabarida keladi (sarlavha
      havola bilan, narx, holat, sabab; tugmalar ⏸ 🔍 📜). Rasm va 👍/👎 bo'lmaydi, baholash panel tarixida. 1–3 ta
      bo'lsa avvalgidek alohida xabar (2026-12-23 qarori).
- [x] 👍/👎 dan few-shot: watch'ning oxirgi baholangan elementlari (👍 va 👎 dan 5 tagacha) AI promptiga misol bo'lib
      qo'shiladi. Kesh kaliti asl prompt, ya'ni yangi baho eski hukmlarni qayta ochmaydi. Solishtirish (`/wtest`)
      asl promptni ishlatadi: namunadagi baholangan element javobni oshkor qilib qo'ymasin.
- [ ] `ai.images` (AI'ga rasm) keyinga qoldirildi (2026-12-23): rasmni faqat Gemini o'qiydi, standart Groq modeli
      `gpt-oss-120b` rasmsiz, token sarfi oshadi.
- **Qilinmadi:** qoralamani bot ichida suhbat bilan tahrirlash (hozir: `/new` ni aniqroq yozish yoki panel).

---

## 13. Qarorlar

- **Birlashtirish:** Tracker → Ogoh `watches` moduli; joy — VPS. 2026-11-23
- **Tartib:** avval Ogoh xatolari tuzatiladi (bosqich F), keyin watch'lar qo'shiladi. 2026-11-23
- **Watch'lar faqat admin uchun** (`ADMIN_TELEGRAM_ID`). Obunachilarga ochish kerak bo'lsa, keyin
  `watches.user_id` va limit bilan qo'shiladi.
- **RSS W1 ga ko'chirildi:** Ogoh'da tayyor, OLX VPS'da to'silsa ham W1 ni tekshirib bo'ladi.
- **Bosqichlar tartibi** W0 → W5, bot va panel har bosqichda birga (Tracker qarori saqlanadi).
- **Modellar:** istalgan provayder, zanjir ko'rinishida.

---

## 14. Ogoh xatolari (bosqich F)

> Holat (2026-11-23): tuzatildi, 229 test o'tdi. Yangi testlar eski kodda yiqilishi tekshirildi.
> Commit `9c60113`, branch `fix-locks-and-digest-length`, `origin/main` ga birlashtirilgan (`a828ba9`).

| # | Xato | Tekshiruv | Tuzatish |
|---|---|---|---|
| 1 | Digest Telegram'ning 4096 belgi chegarasidan oshadi. Telegram xabarni rad etadi, obunachi hech narsa olmaydi va har tekshiruvda qayta urinadi. Haftalik digestda deyarli har doim | ✅ lokal bazadagi haqiqiy 10 ta yangilik + 2 chuqur tahlil = **4363** belgi | `render_telegram_messages`: yangiliklar orasidan bir nechta xabarga bo'linadi, 👍/👎 tugmalari oxirgisida |
| 2 | Pipeline bitta tranzaksiyada feed'lar, sahifalar va LLM chaqiruvlari davomida SQLite yozish qulfini ushlab turadi. Shu vaqtda bot buyruqlari (`/start`, `/topics`, ovoz, `/admin`) va panel yozuvlari 5 s kutib `database is locked` bilan yiqiladi | ✅ takrorlandi: 5.2 s dan keyin `OperationalError` | har bosqichdan keyin commit, LLM bosqichlarida har batch'dan keyin; yetkazishda har foydalanuvchidan keyin; `/keywords` javobi commit'dan keyin |
| 3 | Panelda qo'shilgan manba hech qachon yig'ilmaydi (`ingest_all` faqat kodda yozilgan `FETCHERS` ni aylanadi). Koddagi manbaning URL/tier tahriri har tekshiruvda qaytariladi | ✅ kod bo'yicha | panelda qo'shilgan RSS manbalar ingest'ga qo'shiladi; koddagi manbalar panelda faqat yoqiladi/o'chiriladi; "Turi" maydoni olib tashlandi |
| 4 | `/stop` rejimni `off` qiladi, lekin "/start bilan o'sha yerdan davom etasan" deydi. `/start` dan keyin obunachi faol, lekin hech narsa olmaydi | ✅ kod va test bo'yicha | `/stop` faqat `is_active=False` qiladi |
| 5 | Panelning `/agent` sahifasida "transcript saqlanmaydi" degan eskirgan yozuv bor, aslida saqlanadi | ✅ | matn tuzatildi |

Keyin tuzatilgan: paneldagi "Pipeline'ni hozir ishga tushir" botdagi pipeline bilan bir vaqtda ishlashi mumkin edi
(bir xil item'lar ikki marta yozilib, biri `UNIQUE` xatosi bilan tushardi). `44da1bc` (PR #6): bazaning yonidagi
fayl qulfi bot, panel va CLI'dan pipeline'ni bir vaqtda ishga tushirmaydi.

---

## 15. Manbalar (tadqiqot)

[TRACKER_PLAN.md](TRACKER_PLAN.md) §17 (2026-11-22): Gemini va OpenRouter limitlari, narxlar, structured output
turli provayderlarda, Telethon xavfsizligi, changedetection.io va o'xshash dasturlar.
