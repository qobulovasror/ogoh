"""Watch TOML samples and the key list: shown in the panel and given to the /new assistant."""

TEMPLATE = """name = "yangi-watch"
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

EXAMPLES = {
    "OLX": """name = "macbook-m1"
source = "olx"
url = "https://www.olx.uz/elektronika/kompyutery/noutbuki/q-macbook/"
every = "20m"
icon = "💻"
exclude_any = ["ремонт", "запчаст", "ta'mir"]
price_max = 700
currency = "USD"
ai.prompt = "M1 yoki M2, 16 GB, ekrani butun. Ta'mirlangan bo'lsa, mos emas."
""",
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

KEYS = (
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
