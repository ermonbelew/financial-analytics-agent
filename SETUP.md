# Day Trade Agent — Setup Guide (Phase 0: Brokerage Pipeline)

This gets your agent connected to an Alpaca **paper trading** account (simulated
money). Nothing here risks real funds. Takes about 10 minutes.

---

## What you'll do

1. Create a free Alpaca account
2. Switch to the Paper Trading environment and generate API keys
3. Put the keys in a `.env` file
4. Install dependencies
5. Run the connection test

---

## Step 1 — Create an Alpaca account

1. Go to **https://alpaca.markets** and click **Sign Up**.
2. Register with your email and verify it.
3. You do **not** need to fund anything or finish full brokerage onboarding to
   use paper trading — a paper account is available right away.

## Step 2 — Get your PAPER trading API keys

1. Log in to the Alpaca dashboard.
2. In the top area, switch the environment toggle to **Paper** (sometimes shown
   as "Paper Trading" / a paper account view). This is important — paper keys
   are different from live keys.
3. Find the **API Keys** panel (often labeled "Your API Keys" or under a
   Home/Overview section).
4. Click **Generate New Key** (or "View"/"Regenerate").
5. Copy the two values:
   - **API Key ID** (looks like `PK...`)
   - **Secret Key** (a longer string) — *shown only once*, copy it now.

> If you ever lose the secret, just regenerate a new pair and update your `.env`.

## Step 3 — Add your keys to `.env`

In the project folder (`Day Trade Agent`):

1. Make a copy of the example file and name it `.env`:
   ```bash
   cp .env.example .env
   ```
2. Open `.env` and paste your keys:
   ```
   ALPACA_API_KEY=PKxxxxxxxxxxxxxxxxxxxx
   ALPACA_SECRET_KEY=your_long_secret_here
   ALPACA_PAPER=true
   ```
3. Keep `ALPACA_PAPER=true`. The `.env` file is gitignored and never shared.

## Step 4 — Install dependencies

You need Python 3.10+ installed. Then, from the project folder:

```bash
pip install -r requirements.txt
```

(If you prefer an isolated environment:
`python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`)

## Step 5 — Run the connection test

```bash
python scripts/test_connection.py
```

You should see it:
- load your credentials,
- print your paper account (equity, cash, buying power),
- pull a live AAPL quote and recent price bars,
- place a tiny test order far below market and immediately cancel it.

A successful run ends with **"All systems go."**

---

## Troubleshooting

| Message | Fix |
|--------|-----|
| `ALPACA_API_KEY is missing or still the placeholder` | You haven't created `.env` or haven't pasted real keys. |
| `403 / forbidden` or `unauthorized` | Keys are wrong, or you used **live** keys with `ALPACA_PAPER=true` (or vice-versa). Regenerate **paper** keys. |
| Market data call failed | Often just outside market hours or a data-subscription quirk; the account/order tests still confirm the connection. |
| `ModuleNotFoundError: alpaca` | Run `pip install -r requirements.txt` again (check you're in the right Python env). |

---

## What's in this project

```
Day Trade Agent/
├── daytrader/
│   ├── __init__.py
│   ├── config.py        # loads & validates API keys from .env
│   └── broker.py        # Alpaca wrapper: account, positions, quotes, orders
├── scripts/
│   └── test_connection.py   # end-to-end connection check
├── .env.example         # template for your keys (copy to .env)
├── requirements.txt
└── SETUP.md             # this file
```

The `broker.py` layer has a built-in safety guard: it **refuses to place
real-money orders** unless you explicitly switch off paper mode *and* opt in,
so development can't accidentally trade live.

---

## After this works

Once the connection test passes, the next build is **Phase 1: the daily
research engine** — pulling market data, news, and signals into a daily report,
before any trading logic. Just say the word.
