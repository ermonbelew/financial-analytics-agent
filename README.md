# Financial analytics agent

A rules-based Python program that researches stocks, trades a brokerage
account on a schedule through the Alpaca API, and reports what it did every day.

It is rules-based code. No AI model makes the trading decisions. I built it as
a personal project to run an automated system against real consequences: money
on the line, limits it cannot break, and a daily account of its decisions.

**This is not investment advice.** It is published as a code sample. Automated
trading can lose money quickly. If you run it, start on a paper account.

## What it does

1. **Research.** Builds a universe of stocks, scores each on price action and
   volume, then adds news, analyst and social signals for the top candidates.
2. **Setups.** A trade only exists if it matches a named setup (for example a
   breakout, a pullback to a rising average, or a support bounce). Each setup
   carries an entry zone, a stop based on price structure, and staged targets.
3. **Risk check.** Every proposed trade passes through the risk manager.
4. **Execution.** Orders go to Alpaca. The live quote is re-checked first, and
   the trade is skipped if price has run past the entry zone.
5. **Exits.** Partial profit at the first target with the stop moved to
   breakeven, more at the second, and a trailing stop on the remainder.
6. **Report.** A daily text and an HTML email, plus a weekly summary. Every
   decision, including skipped trades and the reason, is written to a log.

## The limits

`daytrader/risk.py` holds limits the strategy code cannot override:

- A cap on how much of the account one position can hold
- A cap on the number of open positions and on positions in one sector
- A limit on day trades, to stay inside the pattern day trader rule
- Daily and weekly loss halts that stop new trades
- A master switch that is off by default, and a kill switch: create a file
  named `STOP_TRADING` in the project folder and no new trades are placed
- Live orders are refused unless the broker is created with
  `allow_live_orders=True`

## In development

An AI step for the research stage: a language model reads each day's headlines
for the top candidates and returns a score and a one-sentence reason, in place
of the keyword lists in `daytrader/research.py`. The rules and the risk manager
will still make every trading decision. It is not in this repository yet.

## Where to look

| File | What it holds |
|---|---|
| `daytrader/risk.py` | Position sizing, exposure caps, loss halts, kill switch |
| `daytrader/setups.py` | The setup definitions and their entry and exit rules |
| `daytrader/signals.py` | Technical scoring |
| `daytrader/research.py` | News, analyst and social inputs |
| `daytrader/agent.py` | The research and trading cycle |
| `daytrader/execution.py`, `daytrader/broker.py` | Order placement through Alpaca |
| `daytrader/levels.py` | Targets, stops and exit management |
| `daytrader/journal.py`, `daytrader/tradelog.py` | The decision log and trade review |
| `daytrader/report.py`, `daytrader/report_html.py` | Daily and weekly reports |
| `scripts/` | Entry points for scheduled runs, status checks and tests |

## Running it

Requires Python 3.10 or later and a free Alpaca account.

```bash
pip install -r requirements.txt
cp .env.example .env            # then add your Alpaca PAPER keys
cp watchlist.example.txt watchlist.txt
python scripts/test_connection.py
python scripts/run_trading.py
```

`SETUP.md` walks through creating the paper account and keys. The `.sh` files in
`scripts/` are wrappers for a scheduler such as cron or launchd.

Keys, logs, reports and watchlists are excluded by `.gitignore` and are not
part of this repository.

## Built with

Python, alpaca-py, pandas, yfinance
