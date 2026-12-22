"""Steady Tide strategy: variance-first micro-momentum for MPPM(gamma=10).

The race is scored by the Manipulation-Proof Performance Measure at
relative risk aversion gamma = 10 over two 12-hour splits.  At that
gamma the variance penalty is roughly (gamma / 2) * sigma^2 per split,
so a wild swing that ends flat scores far below cash, and one bad split
cannot be bought back by a heroic second split: the measure averages
(1 + r) ** (1 - gamma), which explodes as a split return approaches
-100% and shrinks fast for large positive returns too.

Steady Tide therefore trades like the tide it is named for:

* Only liquid crypto spot (BTC-USD, ETH-USD, SOL-USD).  No leverage, no
  shorting, no options, nothing outside the crypto asset class.
* Position size is a small, capped fraction of equity, scaled by the
  strength of a slow momentum signal and cut hard when realised
  volatility rises.  The book is never all-in.
* Entries require agreement between a fast and a slow exponential
  moving average plus a positive short-horizon return; exits happen on
  signal decay, a trailing stop, or a hard per-position loss cap.
* A daily loss budget flattens the book and stands the bot down for the
  rest of the split.  Protecting a small positive split beats chasing
  a bigger one, because paid places only need MPPM > 0 and rank is
  decided by steady compounding, not by one lucky candle.

Everything in this module is pure and deterministic: given the same
price series and account snapshot it always returns the same decision,
which is what the unit tests pin down.  Network and order placement
live in bot.py.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# Instruments the bot may touch.  Crypto spot only, by construction:
# anything outside this tuple can never be ordered, which keeps the
# out_of_class_fills gate at zero.
TRADEABLE = ("BTC-USD", "ETH-USD", "SOL-USD")

# Venue minimum quantities (from GET /v1/instruments) with headroom, so a
# dust-sized test order is still accepted.
MIN_QTY = {
    "BTC-USD": 0.0001,
    "ETH-USD": 0.003,
    "SOL-USD": 0.06,
}

# Risk budget.  Fractions are of total paper equity.
MAX_GROSS_FRACTION = 0.35        # never more than 35% of equity deployed
MAX_SINGLE_FRACTION = 0.20       # never more than 20% in one symbol
BASE_FRACTION = 0.10             # starting size for a fresh signal
SPLIT_LOSS_BUDGET = 0.006        # flatten + stand down after -0.6% in a split
POSITION_STOP = 0.012            # hard stop: -1.2% on a position's entry price
TRAILING_STOP = 0.008            # give back at most 0.8% from the high-water mark
TAKE_PROFIT = 0.02               # bank a +2% move rather than round-tripping it

FAST_SPAN = 12                   # EMA spans over 5-minute candles
SLOW_SPAN = 48
MOMENTUM_LOOKBACK = 12           # one hour of 5-minute candles
VOL_LOOKBACK = 24                # two hours for realised volatility
TARGET_VOL = 0.004               # per-candle vol the sizing is calibrated to


@dataclass
class Candle:
    """One OHLC bar from the external price feed (venue serves no quotes)."""

    ts: int
    open: float
    high: float
    low: float
    close: float


@dataclass
class Position:
    symbol: str
    qty: float
    entry_price: float
    high_water: float = 0.0

    def __post_init__(self) -> None:
        if self.high_water <= 0:
            self.high_water = self.entry_price

    def unrealised(self, price: float) -> float:
        return (price - self.entry_price) * self.qty


@dataclass
class Decision:
    """What the strategy wants done for one symbol right now."""

    symbol: str
    action: str                  # "buy", "sell", "hold"
    qty: float = 0.0
    reason: str = ""
    signal: float = 0.0          # signed momentum strength, roughly [-1, 1]


@dataclass
class Book:
    equity: float
    cash: float
    positions: dict[str, Position] = field(default_factory=dict)
    split_start_equity: float = 0.0

    @property
    def gross_fraction(self) -> float:
        if self.equity <= 0:
            return 0.0
        deployed = sum(p.qty * p.entry_price for p in self.positions.values())
        return deployed / self.equity

    @property
    def split_return(self) -> float:
        if self.split_start_equity <= 0:
            return 0.0
        return self.equity / self.split_start_equity - 1.0


def ema(values: list[float], span: int) -> float:
    """Exponential moving average of the tail of `values`."""
    if not values:
        raise ValueError("ema needs at least one value")
    alpha = 2.0 / (span + 1.0)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def log_returns(closes: list[float]) -> list[float]:
    return [
        math.log(closes[i] / closes[i - 1])
        for i in range(1, len(closes))
        if closes[i - 1] > 0 and closes[i] > 0
    ]


def realised_vol(closes: list[float], lookback: int = VOL_LOOKBACK) -> float:
    """Per-candle standard deviation of log returns over the lookback."""
    rets = log_returns(closes)[-lookback:]
    if len(rets) < 4:
        return TARGET_VOL
    mean = sum(rets) / len(rets)
    variance = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(max(variance, 0.0))


def momentum_signal(candles: list[Candle]) -> float:
    """Signed trend strength in roughly [-1, 1]; positive means uptrend.

    Combines EMA separation (normalised by price) with the raw
    lookback return, each squashed through tanh so one huge candle
    cannot dominate the sizing.
    """
    closes = [c.close for c in candles]
    if len(closes) < SLOW_SPAN // 2:
        return 0.0
    price = closes[-1]
    if price <= 0:
        return 0.0
    fast = ema(closes[-FAST_SPAN * 3:], FAST_SPAN)
    slow = ema(closes[-SLOW_SPAN * 2:], SLOW_SPAN)
    separation = (fast - slow) / price
    lookback = min(MOMENTUM_LOOKBACK, len(closes) - 1)
    drift = closes[-1] / closes[-1 - lookback] - 1.0
    return 0.6 * math.tanh(separation / 0.002) + 0.4 * math.tanh(drift / 0.01)


def target_fraction(signal: float, vol: float) -> float:
    """Equity fraction to deploy for a signal, volatility-scaled.

    Size grows with signal strength but is cut in inverse proportion to
    realised volatility, and is hard-capped per symbol.  A weak or
    negative signal sizes to zero: this is a long-only spot book.
    """
    if signal <= 0.15:
        return 0.0
    strength = min((signal - 0.15) / 0.6, 1.0)
    vol_scale = TARGET_VOL / max(vol, TARGET_VOL * 0.5)
    vol_scale = min(max(vol_scale, 0.35), 1.5)
    fraction = BASE_FRACTION * (0.5 + strength) * vol_scale
    return min(fraction, MAX_SINGLE_FRACTION)


def round_qty(symbol: str, qty: float) -> float:
    """Round a quantity down to a venue-friendly precision."""
    decimals = {"BTC-USD": 6, "ETH-USD": 5, "SOL-USD": 4}.get(symbol, 6)
    factor = 10 ** decimals
    return math.floor(qty * factor) / factor


def decide(symbol: str, candles: list[Candle], book: Book) -> Decision:
    """One symbol's decision given fresh candles and the current book."""
    if symbol not in TRADEABLE:
        return Decision(symbol, "hold", reason="not in the crypto tradeable set")
    if not candles:
        return Decision(symbol, "hold", reason="no candles")
    price = candles[-1].close
    signal = momentum_signal(candles)
    held = book.positions.get(symbol)

    # Split loss budget first: capital preservation outranks any signal.
    if book.split_return <= -SPLIT_LOSS_BUDGET:
        if held and held.qty > 0:
            return Decision(symbol, "sell", held.qty,
                            "split loss budget hit; flatten and stand down", signal)
        return Decision(symbol, "hold", reason="split loss budget hit; standing down",
                        signal=signal)

    if held and held.qty > 0:
        held.high_water = max(held.high_water, price)
        change = price / held.entry_price - 1.0
        drawdown_from_high = price / held.high_water - 1.0
        if change <= -POSITION_STOP:
            return Decision(symbol, "sell", held.qty,
                            f"hard stop at {change:.2%}", signal)
        if change >= TAKE_PROFIT:
            return Decision(symbol, "sell", held.qty,
                            f"take profit at {change:.2%}", signal)
        if drawdown_from_high <= -TRAILING_STOP and change > 0:
            return Decision(symbol, "sell", held.qty,
                            f"trailing stop, gave back {-drawdown_from_high:.2%}", signal)
        if signal < -0.1:
            return Decision(symbol, "sell", held.qty,
                            "momentum turned negative", signal)
        return Decision(symbol, "hold", reason="position riding the tide", signal=signal)

    # Flat: only enter on a clear, volatility-affordable uptrend, and
    # only while the gross cap leaves room.
    vol = realised_vol([c.close for c in candles])
    fraction = target_fraction(signal, vol)
    if fraction <= 0:
        return Decision(symbol, "hold", reason="signal too weak to enter", signal=signal)
    room = MAX_GROSS_FRACTION - book.gross_fraction
    if room <= 0.01:
        return Decision(symbol, "hold", reason="gross exposure cap reached", signal=signal)
    notional = book.equity * min(fraction, room)
    qty = round_qty(symbol, notional / price)
    if qty < MIN_QTY[symbol]:
        return Decision(symbol, "hold", reason="sized below venue minimum", signal=signal)
    return Decision(symbol, "buy", qty,
                    f"momentum {signal:.2f}, vol {vol:.4f}, "
                    f"deploying {min(fraction, room):.1%} of equity", signal)


def mppm(returns: list[float], gamma: float = 10.0, periods: int = 365) -> float:
    """Annualised MPPM of per-split returns, mirroring the race scorer.

    Used by the bot's status report so the operator sees the same number
    the leaderboard ranks, not a flattering Sharpe in disguise.
    """
    if not returns:
        return 0.0
    if any(1.0 + r <= 0 for r in returns):
        return -100.0
    terms = [(1.0 + r) ** (1.0 - gamma) for r in returns]
    mean_term = sum(terms) / len(terms)
    return (periods / (1.0 - gamma)) * math.log(mean_term)
