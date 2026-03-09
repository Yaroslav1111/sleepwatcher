# SleepOS Chat 🌙

> **Production-ready AI sleep-coaching Telegram bot** with Google Fit integration, adaptive personal calibration, evidence-based insights, and intelligent sleep planning.

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![aiogram 3](https://img.shields.io/badge/aiogram-3.x-blue)](https://docs.aiogram.dev/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

---

## ✨ Features

| Feature | Description |
|---------|-------------|
| 🌅 **Morning Summary** | Auto-sent when sleep data is ready (polls 03:00–10:30 every 10 min) |
| 🌆 **Evening Plan** | Daily at 19:00 – personalized sleep schedule with battery score |
| 🔔 **Pre-sleep Reminder** | 1 hour before your sleep onset target |
| 🔄 **Dynamic Replanning** | Understands "movie ends at 22:30", "I'll be home by midnight" |
| 🧬 **Adaptive Model** | Learns your cycle length, chronotype, latency, circadian stability |
| 💡 **Evidence Insights** | Pearson-r correlations over 7/14/28 days, no hallucinations |
| 📊 **Weekly Report** | Chronotype drift, battery trend, top 3 adaptive changes |
| 🏋️ **Training Integration** | Detects workouts and adjusts recovery planning |
| 🌤️ **Weather Context** | Temperature, humidity, pressure risks via Open-Meteo |
| 🤖 **Multi-LLM** | OpenAI or Gemini, switchable per user |
| 🎭 **Mock Mode** | Full demo without Google Fit credentials |

---

## 🚀 Quick Start (Mock Mode)

```bash
# 1. Clone the repository
git clone https://github.com/Yaroslav1111/sleepwatcher.git
cd sleepwatcher/sleepos_chat

# 2. Create .env file
cp .env.example .env
# Edit .env: set TELEGRAM_BOT_TOKEN=your_token

# 3. Install dependencies
pip install -r requirements.txt

# 4. Run the bot (mock mode is ON by default)
python -m app.bot
```

---

## 🐳 Docker Quick Start

```bash
cp .env.example .env
# Edit .env with your Telegram token

docker-compose up -d
docker-compose logs -f
```

---

## ⚙️ Configuration

All configuration is done via environment variables. Copy `.env.example` to `.env` and fill in your values.

### Required

| Variable | Description |
|----------|-------------|
| `TELEGRAM_BOT_TOKEN` | Get from [@BotFather](https://t.me/BotFather) |

### Optional (Real Google Fit)

| Variable | Description |
|----------|-------------|
| `MOCK_MODE` | Set to `false` for real data (default: `true`) |
| `GOOGLE_CLIENT_ID` | Google OAuth2 client ID |
| `GOOGLE_CLIENT_SECRET` | Google OAuth2 client secret |
| `GOOGLE_REDIRECT_URI` | OAuth callback URL (default: `http://localhost:8080/oauth/callback`) |

### LLM (for narrative summaries)

| Variable | Description |
|----------|-------------|
| `LLM_PROVIDER` | `openai` or `gemini` |
| `OPENAI_API_KEY` | OpenAI API key |
| `OPENAI_MODEL` | Model name (default: `gpt-4o-mini`) |
| `GEMINI_API_KEY` | Google Gemini API key |
| `GEMINI_MODEL` | Model name (default: `gemini-1.5-flash`) |

---

## 📱 Telegram Commands

| Command | Description |
|---------|-------------|
| `/start` | Welcome & onboarding |
| `/connect_fit` | Link Google Fit via OAuth |
| `/provider [openai\|gemini]` | Switch LLM provider |
| `/status` | View metrics, plan & adaptive model |
| `/plan` | Generate tonight's sleep plan now |
| `/sleep` | View last sleep session details |
| `/profile [key] [value]` | View/update profile & preferences |
| `/help` | Command reference |

### Profile keys

```
/profile wake 05:00          # Change default wake time
/profile buffer 75           # Adjust wind-down buffer (minutes)
/profile pref caffeine_cutoff 14:00
```

---

## 🏗️ Architecture

```
sleepos_chat/
├── app/
│   ├── __init__.py          # Package version
│   ├── bot.py               # Telegram bot (aiogram v3)
│   ├── config.py            # pydantic-settings env config
│   ├── models.py            # Pydantic data models
│   ├── repository.py        # Async SQLite CRUD (10 tables)
│   ├── utils_time.py        # Timezone-aware time utilities
│   ├── fit_client.py        # Google Fit REST API + MockFitClient
│   ├── dedupe.py            # Source-priority deduplication
│   ├── metrics.py           # Sleep & activity metrics (deterministic)
│   ├── scoring.py           # 11-component battery score
│   ├── adaptive_model.py    # Personal calibration (auto-learns weekly)
│   ├── planner.py           # Sleep cycle optimizer + constraint parser
│   ├── insights.py          # Evidence-based correlation engine
│   ├── memory.py            # Two-layer conversation memory
│   ├── llm_client.py        # OpenAI / Gemini backend
│   ├── render.py            # Telegram Markdown rendering
│   ├── weather.py           # Open-Meteo integration
│   ├── oauth_server.py      # aiohttp OAuth2 callback server
│   ├── dispatcher.py        # Core orchestrator
│   └── scheduler.py         # APScheduler job management
├── requirements.txt
├── .env.example
├── Dockerfile
├── docker-compose.yml
└── README.md
```

---

## 🔬 Planning Model

The planner is **fully deterministic** (no LLM involved):

1. **Default wake**: 04:00 (configurable per user)
2. **Target sleep**: 7.5h (5 × 90-min cycles, using personal `cycle_length_min`)
3. **Sleep onset** = wake − target_sleep − personal_latency_avg
4. **Phase optimization**: adjusts ±15 min to avoid waking in deep sleep
5. **Wind-down start** = onset − adaptive_buffer (45–120 min based on latency/load)
6. **In-bed time** = onset − 10 min
7. **Pre-sleep notify** = wind-down start time
8. **Cycle options**: 4.5h, 6h, 7.5h, 9h (constrained by available time)
9. **Emergency mode**: if < 4.5h available, minimum-damage plan with warning

### Constraint examples

The bot understands natural language in English and Russian:

```
"The movie ends at 22:30"   → event_end_time: 22:30
"I'll be home by midnight"  → travel_time: 00:00
"Sleep after 23:00"         → latest_sleep_by: 23:00
"Wake me at 05:30"          → early_wake: 05:30
"In 40 minutes"             → relative_min: 40
```

---

## 🧬 Adaptive Model

Auto-learns weekly from your data:

| Parameter | How computed |
|-----------|-------------|
| `personal_cycle_length_min` | Estimated from sleep duration / expected cycles |
| `personal_sleep_latency_avg_min` | 14-day moving avg of awake-before-sleep |
| `chronotype_index` | Mean sleep midpoint deviation from 02:00 |
| `circadian_stability_score` | 1 − (std_dev of bedtime + wake time) / 3h |

---

## 🔋 Battery Score (11 Components)

| Component | Weight | Description |
|-----------|--------|-------------|
| Duration adequacy | 20% | Optimal at 7–9h sleep |
| Sleep efficiency | 10% | Sleep / time in bed |
| Stage quality | 12% | Deep ≥15%, REM ≥20% |
| Fragmentation | 8% | Awake transitions per hour |
| HR delta | 10% | Lower HR vs baseline = better |
| Acute sleep debt | 10% | Last 3 nights vs target |
| Chronic sleep debt | 8% | Last 14 nights vs target |
| Circadian alignment | 8% | Midpoint vs chronotype ideal |
| Stability trend | 5% | 7-day battery trajectory |
| Training load | 5% | High load + short sleep = penalty |
| Sleep pressure match | 4% | Pressure vs actual sleep duration |

---

## 📊 Database Schema

10 SQLite tables (WAL mode, indexed):

- `users` – Telegram user records
- `profile` – Per-user settings & OAuth tokens
- `sleep_sessions` – Raw sleep data with stage breakdown
- `daily_metrics` – All computed metrics per day (31 columns)
- `battery_subscores` – All 11 battery sub-scores per day
- `plans` – Computed sleep plans with constraints
- `adaptive_params` – Personal calibration parameters
- `messages` – Conversation history
- `memory_summaries` – LLM-compressed daily summaries
- `send_state` – Deduplication of morning/evening/presleep sends
- `weekly_snapshots` – Weekly aggregate data

---

## 🔌 Google Fit Setup

1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a project → Enable **Fitness API**
3. OAuth 2.0 → Create credentials → Web application
4. Add redirect URI: `http://localhost:8080/oauth/callback`
5. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` in `.env`
6. Set `MOCK_MODE=false`
7. Use `/connect_fit` in Telegram

**Data source priority**: HealthSync/Huawei GT 3 Pro (100) > Huawei (90) > Samsung (80) > Google Fit (10)

---

## 🧪 Health Sync (Huawei Watch GT 3 Pro)

1. Install [Health Sync](https://play.google.com/store/apps/details?id=nl.appyhapps.healthsync) on Android
2. Connect Huawei Health app
3. Enable sync to Google Fit
4. Connect Google Fit in SleepOS with `/connect_fit`

---

## 🛠️ Development

```bash
# Run with verbose logging
LOG_LEVEL=DEBUG python -m app.bot

# Check DB contents
sqlite3 sleepos.db ".tables"
sqlite3 sleepos.db "SELECT * FROM daily_metrics ORDER BY metric_date DESC LIMIT 5;"
```

---

## 📄 License

MIT © 2024 SleepOS Contributors
