"""
The agent loop — one cycle of research (always) + trading (only when open).

Design for the "research 24/7, trade when open" model:
  - scan(): score the universe, deep-research the top candidates, rank ideas.
    This runs around the clock to catch emerging trends early.
  - execute(): route ideas to equity or options and place paper trades. Only
    called when the market is open AND trading is enabled.
  - log_watch(): records emerging setups overnight/weekends so the next open
    starts informed.

All risk gating still lives in RiskManager; this module just orchestrates.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

from .config import _load_dotenv
from .universe import (load_watchlist, load_catalyst_watchlist,
                       get_catalyst_movers, download_history,
                       get_growth_universe)
from .signals import score_many
from .strategy import apply_research, generate_ideas
from .risk import RiskManager, RiskConfig
from .execution import Executor, ExecutionResult
from .broker import Broker
from .research import research_ticker, get_apewisdom_map
from .options import select_long_call, OptionsExecutor
from .sectors import sector_of, underlying, UNCAPPED
from .levels import clear_level, held_days, position_progress_r
from .tradelog import log_trade
from . import journal

MIN_CONVICTION = 65.0
MAX_TRADES = 4           # per-cycle cap — focus on few high-quality setups (2026-08 mandate)
MAX_PER_SECTOR = 3       # max concurrent positions in one correlated sector
PLAN_SIZE = 8            # session watchlist: the focused hunting list for the day

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
WATCH_LOG = LOG_DIR / "watch.jsonl"
LAST_RESEARCH = LOG_DIR / ".last_research"
STATUS_FILE = LOG_DIR / "status.json"   # shared snapshot for the chat assistant to read
SESSION_PLAN = LOG_DIR / "session_plan.json"


def write_status(broker: Broker) -> None:
    """
    Write a small live snapshot to logs/status.json each cycle. Because the
    agent talks to Alpaca every ~5 min, this file is always near-current and can
    be read by the chat assistant to answer "how's it doing?" without a live
    connection of its own.
    """
    try:
        acct = broker.get_account()
        positions = broker.get_positions()
        try:
            market_open = broker.is_market_open()
        except Exception:
            market_open = None
        data = {
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "market_open": market_open,
            "equity": round(acct.equity, 2),
            "day_pl": round(acct.day_pl, 2),
            "day_pl_pct": round(acct.day_pl_pct, 2),
            "cash": round(acct.cash, 2),
            "buying_power": round(acct.buying_power, 2),
            "open_positions": len(positions),
            "positions": [
                {
                    "symbol": p["symbol"],
                    "market_value": round(p.get("market_value") or 0, 2),
                    "unrealized_pl": round(p.get("unrealized_pl") or 0, 2),
                    "unrealized_plpc": round((p.get("unrealized_plpc") or 0) * 100, 2),
                }
                for p in sorted(positions, key=lambda x: (x.get("unrealized_pl") or 0), reverse=True)
            ],
        }
        STATUS_FILE.write_text(json.dumps(data, indent=2))
    except Exception:
        pass


def _flag(name: str, default: str = "false") -> bool:
    _load_dotenv()
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


def build_session_plan(force: bool = False) -> list[str]:
    """
    Session watchlist (2026-08 mandate): ONE thorough sweep per day builds a
    focused hunting list of the best technical setups; intraday cycles then
    monitor that list plus fresh catalyst movers instead of re-scanning the
    world and hopping tickers. Cached for the calendar day.
    """
    today = dt.date.today().isoformat()
    if not force:
        try:
            plan = json.loads(SESSION_PLAN.read_text())
            if plan.get("date") == today:
                return plan.get("tickers", [])
        except Exception:
            pass
    history = download_history(get_growth_universe(), period="1y")
    signals = score_many(history)
    ideas = generate_ideas(history, signals, min_quality=60.0,
                           max_ideas=PLAN_SIZE)
    payload = {
        "date": today, "built": dt.datetime.now().isoformat(timespec="seconds"),
        "tickers": [i.ticker for i in ideas],
        "setups": {i.ticker: {"setup": i.setup, "quality": round(i.conviction, 1),
                              "zone": [i.entry_lo, i.entry_hi], "stop": i.stop}
                   for i in ideas},
    }
    try:
        SESSION_PLAN.write_text(json.dumps(payload, indent=2))
        log_trade({"event": "session_plan", "date": today,
                   "tickers": payload["tickers"],
                   "setups": {t: s["setup"] for t, s in payload["setups"].items()}})
    except Exception:
        pass
    return payload["tickers"]


def scan(full: bool = False, broker: Broker | None = None):
    """
    Setup-driven scan: session watchlist + today's catalyst movers -> named
    setups with entry zones -> research nudge -> ranked ideas. Zero ideas is a
    normal outcome; no setup means no trade.
    """
    broker = broker or Broker()
    plan = build_session_plan(force=full)
    # Intraday universe: the focused plan + fresh movers (a real catalyst can
    # emerge mid-day, but it must still qualify as a technical setup).
    universe = plan + load_catalyst_watchlist() + get_catalyst_movers()
    history = download_history(universe, period="1y")
    signals = score_many(history)

    # Dedup by UNDERLYING across positions and pending orders, and apply the
    # re-entry COOLDOWN (churn fix: a name exited recently must set up fresh).
    def _underlying(sym: str) -> str:
        lead = ""
        for ch in sym or "":
            if ch.isalpha():
                lead += ch
            else:
                break
        return lead or sym

    held = {_underlying(p["symbol"]) for p in broker.get_positions()}
    held |= broker.get_open_order_underlyings()
    cfg = RiskConfig()
    cooldown = journal.recent_exit_tickers(cfg.reentry_cooldown_days)

    ideas = generate_ideas(history, signals, min_quality=MIN_CONVICTION,
                           max_ideas=MAX_TRADES, exclude=held | cooldown)

    ape = get_apewisdom_map()
    for idea in ideas:
        try:
            apply_research(idea, research_ticker(idea.ticker, ape))
        except Exception:
            pass
    ideas = [i for i in ideas if i.conviction >= MIN_CONVICTION]
    ideas.sort(key=lambda i: i.rank_score, reverse=True)
    return broker, ideas[:MAX_TRADES]


def _forward_conviction(broker: Broker, symbols: list[str], ape=None) -> dict[str, float]:
    """
    HOLD-score for current holdings: the technical posture score (0-100) of
    each name. Note the deliberate asymmetry with new ideas (2026-08 overhaul):
    a holding does NOT need a fresh ENTRY setup to be worth keeping — it needs
    its trend/structure to remain healthy. Requiring a fresh setup to keep a
    position was a key source of churn (50 of 76 exits were rotations).
    """
    out: dict[str, float] = {s: 0.0 for s in symbols}
    if not symbols:
        return out
    try:
        signals = score_many(download_history(list(symbols), period="1y"))
    except Exception:
        return out
    for s in signals:
        if s.ticker in out:
            out[s.ticker] = float(s.score)
    return out


def maybe_rotate(broker: Broker, ideas: list, cfg: RiskConfig,
                 risk: RiskManager) -> dict | None:
    """
    Projection-vs-projection rotation for a full small account.

    When every position slot is taken, instead of skipping every new idea, the
    agent re-scores its current holdings on forward outlook and compares the
    weakest one to the best incoming idea. It sells a holding ONLY when:
      - rotation is enabled, the account is small, trading isn't halted, and the
        PDT day-trade budget still has room;
      - the account is actually at the position cap (a free slot needs no swap);
      - the best new idea clears `rotate_min_conviction`; and
      - that idea's forward conviction beats the weakest holding's by at least
        `rotate_conviction_margin`.

    Crucially, a losing position the research still rates highly is KEPT — being
    red is not a sell signal. Only a genuinely better forward projection wins the
    slot. The freed slot is filled by the normal buy flow on a following pass, so
    we never buy against unsettled sale proceeds. Returns the sell record or None.
    """
    if not cfg.rotation_enabled or not ideas:
        return None
    acct = broker.get_account()
    if not cfg.is_small_account(acct.equity):
        return None
    halted, _why = risk.trading_halted(acct, acct.day_pl_pct)
    if halted:
        return None
    if acct.daytrade_count >= cfg.pdt_day_trade_limit:
        return None  # no day-trade budget — don't risk a same-day round-trip lockout

    positions = broker.get_positions()
    if len(positions) < cfg.max_open_positions:
        return None  # a slot is already free; the normal flow will deploy

    # Rotation DISCIPLINE (2026-08 overhaul; churn fix): at most one rotation
    # per day, and a position must have had time to develop before it can be
    # rotated. 50 of 76 historical exits were rotations — that's ticker-hopping,
    # not position management.
    if journal.rotations_today() >= cfg.max_rotations_per_day:
        return None

    best = max(ideas, key=lambda i: getattr(i, "conviction", 0.0))
    best_conv = float(getattr(best, "conviction", 0.0) or 0.0)
    if best_conv < cfg.rotate_min_conviction:
        return None

    held = {underlying(p["symbol"]): p for p in positions}
    # Ineligible for rotation: positions still inside their development window,
    # and positions that are WORKING (>= 0.5R best progress — never cut a
    # winner just to fund a new idea; that's what the trailing stop is for).
    eligible = {}
    for u, p in held.items():
        age = held_days(p["symbol"])
        if age is not None and age < cfg.rotate_min_hold_days:
            continue
        prog = position_progress_r(p["symbol"])
        if prog is not None and prog >= 0.5:
            continue
        eligible[u] = p
    if not eligible:
        return None

    fwd = _forward_conviction(broker, list(eligible.keys()))
    weakest_u = min(fwd, key=lambda k: fwd[k])
    weakest_conv = fwd[weakest_u]

    if best_conv - weakest_conv < cfg.rotate_conviction_margin:
        log_trade({
            "event": "rotate_hold", "keep": weakest_u,
            "keep_forward_conviction": round(weakest_conv, 1),
            "candidate": best.ticker, "candidate_conviction": round(best_conv, 1),
            "reason": ("Weakest holding's forward outlook still competitive with the "
                       "best new idea; keeping it (red or not). No rotation."),
        })
        return None

    pos = held[weakest_u]
    try:
        order = broker.place_market_order(pos["symbol"], abs(pos["qty"]), side="sell")
    except Exception as e:
        log_trade({"event": "rotate_error", "ticker": pos["symbol"], "error": str(e)})
        return None
    try:
        clear_level(pos["symbol"])
    except Exception:
        pass
    rec = {
        "event": "rotate_sell", "ticker": pos["symbol"], "qty": pos["qty"],
        "sold_forward_conviction": round(weakest_conv, 1),
        "unrealized_plpc": round((pos.get("unrealized_plpc") or 0.0) * 100, 2),
        "for_idea": best.ticker, "for_conviction": round(best_conv, 1),
        "reason": (f"Rotating: {best.ticker} forward conviction {best_conv:.0f} beats held "
                   f"{weakest_u} ({weakest_conv:.0f}) by >= {cfg.rotate_conviction_margin:.0f}. "
                   f"Freed slot fills on the next pass."),
        "order_id": order.get("id"),
    }
    log_trade(rec)
    return rec


def execute(broker: Broker, ideas: list, only_exceptional: bool = False):
    """
    Route ideas to equity/options and place orders (risk-gated).

    only_exceptional=True is the between-cycle "opportunity bypass": it trades ONLY
    ideas that clear the great-play bar (edge >= bypass_edge — strong on technicals
    AND news AND analysts AND social at once), so a real opportunity doesn't wait for
    the next 15-min sweep. Ordinary good ideas are left for the scheduled sweep.
    """
    trading_on = _flag("TRADING_ENABLED")
    options_on = _flag("OPTIONS_ENABLED")
    opt_threshold = float(os.environ.get("OPTIONS_MIN_CONVICTION", "78"))
    cfg = RiskConfig(trading_enabled=trading_on)

    if only_exceptional:
        ideas = [i for i in ideas if (getattr(i, "edge", 0.0) or 0.0) >= cfg.bypass_edge]
        if not ideas:
            return ExecutionResult([], []), None

    # --- Small-account mode: concentrate and respect the PDT day-trade limit ---
    acct = broker.get_account()
    small = cfg.is_small_account(acct.equity)
    if small:
        # Hold fewer, higher-conviction names rather than spreading $1k across 10.
        cfg.max_open_positions = cfg.small_acct_max_positions
        # PDT guard: under $25k you get 3 day trades per rolling 5 business days.
        # When that budget is spent, stop opening new positions (a fresh entry plus
        # its protective exit can round-trip same day and trip the lockout). Existing
        # exits still run — this only blocks NEW entries.
        if acct.daytrade_count >= cfg.pdt_day_trade_limit:
            reason = (f"PDT limit reached: {acct.daytrade_count}/{cfg.pdt_day_trade_limit} "
                      f"day trades used (rolling 5d). Holding — no new entries.")
            log_trade({"event": "pdt_halt", "reason": reason, "n_ideas": len(ideas)})
            return (ExecutionResult([], [{"ticker": i.ticker, "reason": reason} for i in ideas]),
                    None)

    risk = RiskManager(cfg)

    # --- Rotation: if full, consider freeing a slot for a clearly stronger idea ---
    # Compares each holding's FORWARD projection against the best new idea and sells
    # the weakest only when the new idea wins by a clear margin. A red position the
    # research still likes is kept. The freed slot fills on a following pass.
    if small:
        try:
            maybe_rotate(broker, ideas, cfg, risk)
        except Exception as e:
            log_trade({"event": "rotate_error", "error": str(e)})

    # --- Sector cap: never hold more than MAX_PER_SECTOR in one correlated group ---
    sector_count: dict[str, int] = {}
    for p in broker.get_positions():
        sec = sector_of(underlying(p["symbol"]))
        if sec not in UNCAPPED:
            sector_count[sec] = sector_count.get(sec, 0) + 1
    admitted = []
    for i in ideas:
        sec = sector_of(i.ticker)
        if sec not in UNCAPPED and sector_count.get(sec, 0) >= MAX_PER_SECTOR:
            log_trade({"event": "skip", "ticker": i.ticker,
                       "reason": f"sector cap reached ({sec}, max {MAX_PER_SECTOR})"})
            continue
        admitted.append(i)
        if sec not in UNCAPPED:
            sector_count[sec] = sector_count.get(sec, 0) + 1
    ideas = admitted

    equity_ideas, option_ideas = [], []
    for i in ideas:
        (option_ideas if (options_on and i.conviction >= opt_threshold)
         else equity_ideas).append(i)

    # Run options first; any high-conviction name whose option doesn't fit the
    # premium cap falls back to an equity trade so we still act on the thesis.
    opt = None
    if option_ideas:
        picks = [(i, select_long_call(broker, i.ticker, i.entry, target_dte=35))
                 for i in option_ideas]
        opt = OptionsExecutor(broker, risk).run(picks)
        placed = {p["ticker"] for p in opt.placed}
        equity_ideas += [i for i in option_ideas if i.ticker not in placed]

    eq = Executor(broker, risk).run(equity_ideas)
    return eq, opt


def execute_extended(broker: Broker, ideas: list, session: str):
    """
    Guarded pre/after-market execution. STOCKS ONLY (options can't trade outside
    regular hours) and ONLY for great-play ideas (edge >= bypass_edge). Uses a
    LIMIT order with extended_hours=True, capped so it never pays more than
    EXTENDED_HOURS_MAX_SLIPPAGE_PCT above the idea's entry. Off by default
    (EXTENDED_HOURS_ENABLED).

    Tradeoff the user accepted: extended-hours entries can't carry an attached
    bracket stop (exchange limitation), so the position is unprotected until the
    regular session. Kept rare (great-play only) and bounded by the daily loss halt.
    """
    if not _flag("EXTENDED_HOURS_ENABLED"):
        return None
    trading_on = _flag("TRADING_ENABLED")
    cfg = RiskConfig(trading_enabled=trading_on)
    ideas = [i for i in ideas if (getattr(i, "edge", 0.0) or 0.0) >= cfg.bypass_edge]
    if not ideas:
        return None

    risk = RiskManager(cfg)
    res = ExecutionResult([], [])
    acct = broker.get_account()
    halted, why = risk.trading_halted(acct, acct.day_pl_pct)
    if halted:
        for i in ideas:
            res.skipped.append({"ticker": i.ticker, "reason": why})
        return res
    if cfg.is_small_account(acct.equity) and acct.daytrade_count >= cfg.pdt_day_trade_limit:
        for i in ideas:
            res.skipped.append({"ticker": i.ticker, "reason": "PDT day-trade budget used."})
        return res

    positions = broker.get_positions()
    held = {p["symbol"] for p in positions}
    open_count = len(positions)
    gross = sum((p.get("market_value") or 0.0) for p in positions)
    cash = getattr(acct, "cash", None)
    max_slip = float(os.environ.get("EXTENDED_HOURS_MAX_SLIPPAGE_PCT", "1.0")) / 100.0

    for i in ideas:
        if i.ticker in held:
            res.skipped.append({"ticker": i.ticker, "reason": "already held"})
            continue
        d = risk.size_equity_trade(
            equity=acct.equity, entry=i.entry, stop=i.stop, open_positions=open_count,
            gross_exposure=gross, conviction=getattr(i, "conviction", 0.0),
            edge=getattr(i, "edge", None), cash=cash)
        if not d.approved:
            res.skipped.append({"ticker": i.ticker, "reason": d.reason})
            continue
        # Limit price: don't pay more than max_slip above the planned entry; also
        # don't chase above the live ask if we can read it.
        try:
            q = broker.get_latest_quote(i.ticker)
            ref = q.get("ask_price") or i.entry
        except Exception:
            ref = i.entry
        limit_price = round(min(ref, i.entry * (1.0 + max_slip)), 2)
        try:
            order = broker.place_limit_order(i.ticker, d.qty, limit_price,
                                             side="buy", extended_hours=True)
        except Exception as e:
            res.skipped.append({"ticker": i.ticker, "reason": f"order error: {e}"})
            log_trade({"event": "error_ext", "ticker": i.ticker, "error": str(e)})
            continue
        open_count += 1
        gross += d.notional
        if cash is not None:
            cash = max(0.0, cash - d.notional)
        rec = {
            "event": "open_ext", "ticker": i.ticker, "session": session, "qty": d.qty,
            "limit": limit_price, "entry": i.entry, "stop": i.stop, "target": i.target,
            "note": "extended-hours limit; no attached stop until regular open",
            "conviction": getattr(i, "conviction", 0.0), "thesis": i.thesis,
            "order_id": order.get("id"),
        }
        res.placed.append(rec)
        log_trade(rec)
    return res


def log_watch(ideas: list) -> None:
    """Record emerging setups (used when the market is closed)."""
    if not ideas:
        return
    ts = dt.datetime.now().isoformat(timespec="seconds")
    with WATCH_LOG.open("a") as f:
        for i in ideas:
            f.write(json.dumps({
                "timestamp": ts, "ticker": i.ticker,
                "conviction": round(i.conviction, 1), "entry": i.entry,
                "thesis": i.thesis,
            }) + "\n")


TRADE_PASS = LOG_DIR / ".last_trade_pass"


def trade_pass_due(min_minutes: int = 15) -> bool:
    """True if it's been >= min_minutes since the last FULL trade sweep. The 5-min
    heartbeat uses this so normal trading happens every ~15 min, while the
    opportunity bypass can still act on great plays in between."""
    try:
        last = dt.datetime.fromisoformat(TRADE_PASS.read_text().strip())
        return (dt.datetime.now() - last).total_seconds() >= min_minutes * 60
    except Exception:
        return True


def mark_trade_pass() -> None:
    try:
        TRADE_PASS.write_text(dt.datetime.now().isoformat(timespec="seconds"))
    except Exception:
        pass


def research_due(min_minutes: int = 55) -> bool:
    """Throttle off-hours research so we don't hammer data APIs overnight."""
    try:
        last = dt.datetime.fromisoformat(LAST_RESEARCH.read_text().strip())
        return (dt.datetime.now() - last).total_seconds() >= min_minutes * 60
    except Exception:
        return True


def mark_research() -> None:
    try:
        LAST_RESEARCH.write_text(dt.datetime.now().isoformat(timespec="seconds"))
    except Exception:
        pass
