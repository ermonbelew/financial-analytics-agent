"""
Broker connection layer for the Day Trade Agent.

Wraps the official Alpaca SDK (alpaca-py) so the rest of the system has one
clean, well-named interface for: account info, positions, market data, and
order placement. Defaults to PAPER trading.

Docs: https://docs.alpaca.markets/  |  SDK: https://github.com/alpacahq/alpaca-py
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional

from alpaca.trading.client import TradingClient
from alpaca.trading.requests import (
    MarketOrderRequest,
    LimitOrderRequest,
    GetOrdersRequest,
)
from alpaca.trading.enums import OrderSide, TimeInForce, QueryOrderStatus
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockLatestQuoteRequest, StockBarsRequest
from alpaca.data.timeframe import TimeFrame

from .config import Settings, load_settings

logger = logging.getLogger(__name__)


@dataclass
class AccountSummary:
    """Human-readable snapshot of the brokerage account."""

    account_number: str
    status: str
    currency: str
    equity: float
    cash: float
    buying_power: float
    portfolio_value: float
    last_equity: float
    pattern_day_trader: bool
    daytrade_count: int
    trading_blocked: bool

    @property
    def day_pl(self) -> float:
        """Dollar change in equity since the prior trading day's close."""
        return self.equity - self.last_equity

    @property
    def day_pl_pct(self) -> float:
        if not self.last_equity:
            return 0.0
        return (self.equity - self.last_equity) / self.last_equity * 100.0

    def pretty(self) -> str:
        return (
            f"Account {self.account_number} [{self.status}]\n"
            f"  Equity:        ${self.equity:,.2f}\n"
            f"  Cash:          ${self.cash:,.2f}\n"
            f"  Buying power:  ${self.buying_power:,.2f}\n"
            f"  Portfolio:     ${self.portfolio_value:,.2f}\n"
            f"  Today's P&L:   ${self.day_pl:,.2f} ({self.day_pl_pct:+.2f}%)\n"
            f"  Day trades used (rolling 5d): {self.daytrade_count}\n"
            f"  Pattern day trader: {self.pattern_day_trader}\n"
            f"  Trading blocked:    {self.trading_blocked}"
        )


class Broker:
    """
    Thin, safe wrapper around Alpaca's trading + market-data clients.

    Always defaults to paper trading. A live (real-money) client will refuse to
    place orders unless `allow_live_orders=True` is explicitly passed, to guard
    against accidental real trades during development.
    """

    def __init__(self, settings: Optional[Settings] = None, allow_live_orders: bool = False):
        self.settings = settings or load_settings()
        self.settings.validate()
        # Live real-money orders require TWO deliberate switches so nothing trades
        # real money by accident: ALPACA_PAPER=false AND ALLOW_LIVE_ORDERS=true
        # (or an explicit allow_live_orders=True passed in code). With either one
        # missing, _guard_orders() refuses to place orders on a live account.
        env_allow = os.environ.get("ALLOW_LIVE_ORDERS", "").strip().lower() in {
            "1", "true", "yes", "on"}
        self.allow_live_orders = allow_live_orders or env_allow

        self.trading = TradingClient(
            api_key=self.settings.api_key,
            secret_key=self.settings.secret_key,
            paper=self.settings.paper,
        )
        # Market data client uses the same keys; data is independent of paper/live.
        self.data = StockHistoricalDataClient(
            api_key=self.settings.api_key,
            secret_key=self.settings.secret_key,
        )
        # Options data client (best-effort; available in recent alpaca-py).
        try:
            from alpaca.data.historical.option import OptionHistoricalDataClient
            self.option_data = OptionHistoricalDataClient(
                api_key=self.settings.api_key,
                secret_key=self.settings.secret_key,
            )
        except Exception as e:  # pragma: no cover
            logger.warning("Options data client unavailable: %s", e)
            self.option_data = None
        logger.info("Broker initialised in %s mode.", self.settings.mode)

    # ----------------------------------------------------------------- account
    def get_account(self) -> AccountSummary:
        a = self.trading.get_account()
        return AccountSummary(
            account_number=str(a.account_number),
            status=str(a.status),
            currency=str(a.currency),
            equity=float(a.equity or 0),
            cash=float(a.cash or 0),
            buying_power=float(a.buying_power or 0),
            portfolio_value=float(a.portfolio_value or 0),
            last_equity=float(a.last_equity or 0),
            pattern_day_trader=bool(a.pattern_day_trader),
            # Alpaca sometimes returns None for daytrade_count; treat as 0.
            daytrade_count=int(a.daytrade_count or 0),
            trading_blocked=bool(a.trading_blocked),
        )

    def get_portfolio_history(self, period: str = "1M", timeframe: str = "1D") -> dict:
        """
        Equity curve over time for the account, for charting.
        Returns {"timestamps": [...iso...], "equity": [...float...]}.
        Degrades to empty lists if unavailable.
        """
        try:
            from alpaca.trading.requests import GetPortfolioHistoryRequest
            import datetime as _dt

            req = GetPortfolioHistoryRequest(period=period, timeframe=timeframe)
            h = self.trading.get_portfolio_history(req)
            ts = [
                _dt.datetime.fromtimestamp(t, tz=_dt.timezone.utc).isoformat()
                for t in (h.timestamp or [])
            ]
            eq = [float(e) for e in (h.equity or []) if e is not None]
            # Align lengths defensively
            n = min(len(ts), len(eq))
            return {"timestamps": ts[:n], "equity": eq[:n]}
        except Exception as e:
            logger.warning("Portfolio history unavailable: %s", e)
            return {"timestamps": [], "equity": []}

    def get_positions(self) -> list[dict]:
        positions = self.trading.get_all_positions()
        return [
            {
                "symbol": p.symbol,
                "qty": float(p.qty),
                "side": str(p.side),
                "avg_entry_price": float(p.avg_entry_price),
                "current_price": float(p.current_price) if p.current_price else None,
                "market_value": float(p.market_value) if p.market_value else None,
                "unrealized_pl": float(p.unrealized_pl) if p.unrealized_pl else None,
                "unrealized_plpc": float(p.unrealized_plpc) if p.unrealized_plpc else None,
                "intraday_pl": float(p.unrealized_intraday_pl) if getattr(p, "unrealized_intraday_pl", None) else None,
                "intraday_plpc": float(p.unrealized_intraday_plpc) if getattr(p, "unrealized_intraday_plpc", None) else None,
            }
            for p in positions
        ]

    # ------------------------------------------------------------------- market
    def is_market_open(self) -> bool:
        return bool(self.trading.get_clock().is_open)

    def session(self) -> str:
        """
        Current trading session: 'regular', 'pre' (4:00-9:30 ET),
        'after' (16:00-20:00 ET), or 'closed'. Fails safe to 'closed' if the ET
        time can't be determined, so we never trade when unsure. Holidays are not
        special-cased — an order on a holiday is simply rejected by the broker.
        """
        try:
            if self.is_market_open():
                return "regular"
        except Exception:
            return "closed"
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo
            now = datetime.now(ZoneInfo("America/New_York"))
            if now.weekday() >= 5:
                return "closed"
            mins = now.hour * 60 + now.minute
            if 4 * 60 <= mins < 9 * 60 + 30:
                return "pre"
            if 16 * 60 <= mins < 20 * 60:
                return "after"
            return "closed"
        except Exception:
            return "closed"

    def market_clock(self) -> dict:
        c = self.trading.get_clock()
        return {
            "is_open": bool(c.is_open),
            "next_open": str(c.next_open),
            "next_close": str(c.next_close),
            "timestamp": str(c.timestamp),
        }

    def get_latest_quote(self, symbol: str) -> dict:
        req = StockLatestQuoteRequest(symbol_or_symbols=symbol)
        quotes = self.data.get_stock_latest_quote(req)
        q = quotes[symbol]
        return {
            "symbol": symbol,
            "bid_price": float(q.bid_price),
            "ask_price": float(q.ask_price),
            "bid_size": float(q.bid_size),
            "ask_size": float(q.ask_size),
            "timestamp": str(q.timestamp),
        }

    def get_recent_bars(self, symbol: str, days: int = 30) -> list[dict]:
        from datetime import datetime, timedelta, timezone

        start = datetime.now(timezone.utc) - timedelta(days=days)
        req = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=TimeFrame.Day,
            start=start,
        )
        bars = self.data.get_stock_bars(req)
        return [
            {
                "timestamp": str(b.timestamp),
                "open": float(b.open),
                "high": float(b.high),
                "low": float(b.low),
                "close": float(b.close),
                "volume": float(b.volume),
            }
            for b in bars[symbol]
        ]

    # -------------------------------------------------------------------- orders
    def _guard_orders(self) -> None:
        """Refuse to place orders on a LIVE account unless explicitly allowed."""
        if not self.settings.paper and not self.allow_live_orders:
            raise PermissionError(
                "Refusing to place a LIVE (real-money) order. This account is in "
                "LIVE mode but allow_live_orders=False. Set ALPACA_PAPER=true to "
                "trade on paper, or construct Broker(allow_live_orders=True) only "
                "when you intend to trade real money."
            )

    def place_market_order(self, symbol: str, qty: float, side: str = "buy") -> dict:
        """Place a market order. side = 'buy' or 'sell'."""
        self._guard_orders()
        order_side = OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL
        req = MarketOrderRequest(
            symbol=symbol,
            qty=qty,
            side=order_side,
            time_in_force=TimeInForce.DAY,
        )
        order = self.trading.submit_order(req)
        logger.info("Submitted %s market order: %s x%s -> id %s",
                    side, symbol, qty, order.id)
        return self._order_to_dict(order)

    def place_notional_order(self, symbol: str, notional: float, side: str = "buy") -> dict:
        """
        Buy/sell a DOLLAR amount of a stock (fractional shares). Market, DAY.
        Fractional orders can't be bracketed, so protective stops are managed in
        software (see daytrader/levels.py). Used for small accounts.
        """
        self._guard_orders()
        order_side = OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL
        req = MarketOrderRequest(
            symbol=symbol,
            notional=round(notional, 2),
            side=order_side,
            time_in_force=TimeInForce.DAY,
        )
        order = self.trading.submit_order(req)
        logger.info("Submitted %s notional order: %s $%s -> id %s",
                    side, symbol, round(notional, 2), order.id)
        return self._order_to_dict(order)

    def place_limit_order(self, symbol: str, qty: float, limit_price: float,
                          side: str = "buy", extended_hours: bool = False) -> dict:
        self._guard_orders()
        order_side = OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL
        req = LimitOrderRequest(
            symbol=symbol,
            qty=qty,
            side=order_side,
            limit_price=limit_price,
            time_in_force=TimeInForce.DAY,   # required for extended-hours orders
            extended_hours=extended_hours,
        )
        order = self.trading.submit_order(req)
        logger.info("Submitted %s limit order: %s x%s @ %s -> id %s",
                    side, symbol, qty, limit_price, order.id)
        return self._order_to_dict(order)

    def place_bracket_order(self, symbol: str, qty: float, take_profit: float,
                            stop_loss: float, side: str = "buy") -> dict:
        """
        Place an equity bracket order: entry + attached take-profit and stop-loss.
        The stop-loss is what enforces our per-trade risk in the market.
        """
        self._guard_orders()
        from alpaca.trading.requests import TakeProfitRequest, StopLossRequest
        from alpaca.trading.enums import OrderClass

        order_side = OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL
        req = MarketOrderRequest(
            symbol=symbol,
            qty=qty,
            side=order_side,
            time_in_force=TimeInForce.DAY,
            order_class=OrderClass.BRACKET,
            take_profit=TakeProfitRequest(limit_price=round(take_profit, 2)),
            stop_loss=StopLossRequest(stop_price=round(stop_loss, 2)),
        )
        order = self.trading.submit_order(req)
        logger.info("Bracket %s %s x%s tp=%s sl=%s -> %s",
                    side, symbol, qty, take_profit, stop_loss, order.id)
        return self._order_to_dict(order)

    # -------------------------------------------------------------- options
    def get_option_contracts(self, symbol: str, dte_min: int = 25,
                             dte_max: int = 50, option_type: str = "call") -> list:
        """List active option contracts for a symbol within a DTE window."""
        from datetime import date, timedelta
        from alpaca.trading.requests import GetOptionContractsRequest
        from alpaca.trading.enums import ContractType, AssetStatus

        today = date.today()
        req = GetOptionContractsRequest(
            underlying_symbols=[symbol],
            status=AssetStatus.ACTIVE,
            type=ContractType.CALL if option_type == "call" else ContractType.PUT,
            expiration_date_gte=today + timedelta(days=dte_min),
            expiration_date_lte=today + timedelta(days=dte_max),
            limit=1000,
        )
        res = self.trading.get_option_contracts(req)
        return list(getattr(res, "option_contracts", []) or [])

    def get_option_quote(self, option_symbol: str) -> dict:
        """Latest bid/ask for an option contract (OCC symbol)."""
        if self.option_data is None:
            return {}
        from alpaca.data.requests import OptionLatestQuoteRequest
        q = self.option_data.get_option_latest_quote(
            OptionLatestQuoteRequest(symbol_or_symbols=option_symbol))
        o = q[option_symbol]
        return {
            "bid": float(o.bid_price) if o.bid_price else 0.0,
            "ask": float(o.ask_price) if o.ask_price else 0.0,
        }

    def place_option_order(self, option_symbol: str, qty: float, side: str = "buy") -> dict:
        """Place a single-leg option market order (buy-to-open a long call/put)."""
        self._guard_orders()
        order_side = OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL
        req = MarketOrderRequest(
            symbol=option_symbol, qty=qty, side=order_side,
            time_in_force=TimeInForce.DAY,
        )
        order = self.trading.submit_order(req)
        logger.info("Option %s %s x%s -> %s", side, option_symbol, qty, order.id)
        return self._order_to_dict(order)

    def get_orders(self, status: str = "open") -> list[dict]:
        status_map = {
            "open": QueryOrderStatus.OPEN,
            "closed": QueryOrderStatus.CLOSED,
            "all": QueryOrderStatus.ALL,
        }
        req = GetOrdersRequest(status=status_map.get(status, QueryOrderStatus.OPEN))
        return [self._order_to_dict(o) for o in self.trading.get_orders(req)]

    def get_open_order_underlyings(self) -> set[str]:
        """Underlying symbols of all open orders (options mapped to underlying)."""
        try:
            out: set[str] = set()
            for o in self.get_orders(status="open"):
                sym = o.get("symbol", "") or ""
                under = "".join(c for c in sym if c.isalpha())
                # OCC option symbols are LETTERS+DIGITS; take the leading letters.
                lead = ""
                for ch in sym:
                    if ch.isalpha():
                        lead += ch
                    else:
                        break
                out.add(lead or under or sym)
            return out
        except Exception:
            return set()

    def cancel_order(self, order_id: str) -> None:
        self.trading.cancel_order_by_id(order_id)
        logger.info("Cancelled order %s", order_id)

    def cancel_all_orders(self) -> None:
        self.trading.cancel_orders()
        logger.info("Cancelled all open orders.")

    @staticmethod
    def _order_to_dict(o) -> dict:
        return {
            "id": str(o.id),
            "symbol": o.symbol,
            "qty": float(o.qty) if o.qty else None,
            "side": str(o.side),
            "type": str(o.order_type),
            "status": str(o.status),
            "limit_price": float(o.limit_price) if o.limit_price else None,
            "filled_qty": float(o.filled_qty) if o.filled_qty else 0.0,
            "filled_avg_price": float(o.filled_avg_price) if o.filled_avg_price else None,
            "submitted_at": str(o.submitted_at),
        }
