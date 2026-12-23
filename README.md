# Ogoh

[![CI](https://github.com/qobulovasror/ogoh/actions/workflows/ci.yml/badge.svg)](https://github.com/qobulovasror/ogoh/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)

**English** · [O'zbekcha](README.uz.md)

A Telegram bot that reads AI news so you don't have to. It collects stories from 12 sources, merges duplicates, scores each one with Gemini and sends every subscriber a digest of the topics they chose, in Uzbek or English.

It also answers questions with a search agent (`/ask`), and alerts the admin when a listing, feed or web page they watch changes.

## Features

- **Personal digests.** Ten topics, custom keywords, an importance threshold, and instant, daily or weekly delivery in the reader's own time zone.
- **Duplicate detection.** One story covered by several outlets arrives once, told by the most authoritative source.
- **Full-text scoring.** When a feed only gives a short lead, the bot fetches the article before scoring it. One flagship OpenAI announcement went from 2/10 to 10/10 this way.
- **Daily deep dive.** The day's most important story gets a short analysis linked to earlier news in the database.
- **`/ask` agent.** Searches its own archive first and the web second, with hard limits on steps, searches and questions per day.
- **Watches.** Track OLX listings, RSS feeds, public Telegram channels, JSON APIs or any page. Rules filter first, then an optional AI check. `/new <link and description>` drafts a watch for you.
- **Admin panel.** Sources, stories, users, agent transcripts and watches in one FastAPI app.

## How it works

```mermaid
flowchart LR
    S[12 sources] --> I[Ingest and normalize]
    I --> D[Dedupe]
    D --> X[Fetch full text]
    X --> E[Score, tag, summarize]
    E --> R[Daily deep dive]
    R --> M[Match to each user]
    M --> T[Telegram digest]
    DB[(SQLite)] --- E
    DB --- A["/ask agent"]
    A --> W[Web search]
    P[Admin panel] --- DB
```

The bot runs the pipeline every 20 minutes. That is about 50 LLM calls a day, which was about 3% of the Gemini free tier when measured. If Gemini fails, the work falls back to Groq when a key is set.

## Quick start

You need [uv](https://docs.astral.sh/uv/), a [Gemini API key](https://aistudio.google.com/apikey) and a bot token from [@BotFather](https://t.me/BotFather).

```bash
git clone https://github.com/qobulovasror/ogoh.git
cd ogoh
uv sync
cp .env.example .env   # set GEMINI_API_KEY and TELEGRAM_BOT_TOKEN
uv run ogoh-bot        # bot and pipeline
```

To try collection without any keys:

```bash
uv run ogoh --dry-run
```

| Command | What it does |
|---|---|
| `uv run ogoh-bot` | Runs the bot and the pipeline |
| `uv run ogoh-admin` | Runs the admin panel on `127.0.0.1:8000` |
| `uv run ogoh` | Runs the pipeline once and prints the result |
| `uv run ogoh-watch` | Imports, exports, runs and tests watches |

## Configuration

Only the two keys above are required. Every other setting has a default and is described in [.env.example](.env.example). The most useful ones:

| Variable | Purpose |
|---|---|
| `ADMIN_TELEGRAM_ID` | The one account that can use the admin panel and watches |
| `GROQ_API_KEY` | Fallback LLM on a separate quota |
| `TAVILY_API_KEY` | Web search for `/ask`; without it the agent uses only its archive |
| `REDIS_URL` | Keeps `/ask` conversations across restarts |
| `WATCH_QUIET_HOURS` | Hours when watch alerts arrive silently, for example `23-8` |

## Deployment

```bash
cp .env.example .env
docker compose up -d --build
```

This starts the bot and the admin panel on one shared SQLite volume. Migrations run when the bot starts. Back up by copying one file:

```bash
docker compose cp bot:/data/ogoh.db ./backup.db
```

- **Run only one bot per token.** A second copy makes Telegram return `409 Conflict` to both.
- **The panel listens on loopback only.** Reach it with `ssh -L 8000:127.0.0.1:8000 <server>`, or put TLS in front before exposing it.

## Project structure

```
src/ogoh/
├── sources/     feed and changelog adapters
├── pipeline/    ingest, dedupe, extract, enrich, research, match, digest
├── llm/         Gemini and Groq providers, key rotation, fallback
├── agent/       /ask loop, archive and web search, budget, cache
├── watches/     watch rules, sources, AI verdicts, CLI
├── bot/         aiogram handlers and keyboards
├── admin/       FastAPI panel
├── db/          SQLAlchemy models
└── migrations/  Alembic
```

## Tests

```bash
uv run pytest
```

292 tests, run on every push.

## Limitations

- Anthropic has no news feed, so only its release notes and Claude Code releases are covered.
- Some sites block bots. Their stories are scored on the feed's short text.
- 👍/👎 on news is stored but does not affect ranking yet. On watches it already guides the AI.

## Documentation

The design notes are in Uzbek: [architecture and decisions](PLAN.md), [search agent](AGENT_PLAN.md), [watches](WATCH_PLAN.md). The [Uzbek README](README.uz.md) covers every bot command and watch option.

## License

[MIT](LICENSE)
