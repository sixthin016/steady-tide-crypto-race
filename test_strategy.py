"""Unit tests for the Steady Tide strategy and bind nonce.

Run with:  python3 -m unittest test_strategy -v
Pure stdlib, no network: every series here is synthetic and seeded by
construction, so the suite is deterministic on any machine.
"""

from __future__ import annotations

import math
import re
import unittest

from bind import bind_nonce
from strategy import (
    MAX_GROSS_FRACTION,
    MAX_SINGLE_FRACTION,
    Book,
    Candle,
    Position,
    decide,
    ema,
    momentum_signal,
    mppm,
    realised_vol,
    round_qty,
    target_fraction,
)


def series(start: float, drift: float, n: int = 160, wiggle: float = 0.0) -> list[Candle]:
    candles = []
    price = start
    for i in range(n):
        price *= 1.0 + drift + wiggle * math.sin(i / 3.0)
        candles.append(Candle(ts=1_700_000_000 + i * 300, open=price,
                              high=price * 1.001, low=price * 0.999, close=price))
    return candles


def flat_book(equity: float = 100_000.0) -> Book:
    return Book(equity=equity, cash=equity, split_start_equity=equity)


class TestIndicators(unittest.TestCase):
    def test_ema_of_constant_series_is_the_constant(self) -> None:
        self.assertAlmostEqual(ema([42.0] * 30, 12), 42.0)

    def test_ema_tracks_a_rise(self) -> None:
        values = [float(i) for i in range(1, 60)]
        self.assertGreater(ema(values, 5), ema(values, 30))

    def test_momentum_positive_in_uptrend_negative_in_downtrend(self) -> None:
        self.assertGreater(momentum_signal(series(100.0, 0.001)), 0.3)
        self.assertLess(momentum_signal(series(100.0, -0.001)), -0.3)

    def test_momentum_flat_is_near_zero(self) -> None:
        self.assertAlmostEqual(momentum_signal(series(100.0, 0.0)), 0.0, places=6)

    def test_vol_rises_with_wiggle(self) -> None:
        calm = realised_vol([c.close for c in series(100.0, 0.0)])
        wild = realised_vol([c.close for c in series(100.0, 0.0, wiggle=0.01)])
        self.assertGreater(wild, calm)


class TestSizing(unittest.TestCase):
    def test_weak_signal_sizes_to_zero(self) -> None:
        self.assertEqual(target_fraction(0.1, 0.004), 0.0)
        self.assertEqual(target_fraction(-0.8, 0.004), 0.0)

    def test_size_never_exceeds_single_cap(self) -> None:
        for signal in (0.2, 0.5, 1.0):
            for vol in (0.0005, 0.004, 0.05):
                self.assertLessEqual(target_fraction(signal, vol),
                                     MAX_SINGLE_FRACTION)

    def test_higher_vol_means_smaller_size(self) -> None:
        self.assertGreater(target_fraction(0.9, 0.002),
                           target_fraction(0.9, 0.02))

    def test_round_qty_rounds_down(self) -> None:
        self.assertEqual(round_qty("BTC-USD", 0.123456789), 0.123456)
        self.assertEqual(round_qty("SOL-USD", 1.23456), 1.2345)


class TestDecisions(unittest.TestCase):
    def test_enters_a_clean_uptrend_within_caps(self) -> None:
        decision = decide("BTC-USD", series(90_000.0, 0.0012), flat_book())
        self.assertEqual(decision.action, "buy")
        notional = decision.qty * series(90_000.0, 0.0012)[-1].close
        self.assertLessEqual(notional / 100_000.0, MAX_SINGLE_FRACTION + 1e-9)
        self.assertLessEqual(notional / 100_000.0, MAX_GROSS_FRACTION)

    def test_stays_flat_in_a_downtrend(self) -> None:
        decision = decide("ETH-USD", series(3_000.0, -0.0012), flat_book())
        self.assertEqual(decision.action, "hold")

    def test_refuses_non_crypto_symbols(self) -> None:
        decision = decide("AAPL", series(200.0, 0.002), flat_book())
        self.assertEqual(decision.action, "hold")
        self.assertIn("crypto", decision.reason)

    def test_hard_stop_exits_a_losing_position(self) -> None:
        book = flat_book()
        book.positions["BTC-USD"] = Position("BTC-USD", 0.1, 100_000.0)
        decision = decide("BTC-USD", series(97_000.0, 0.0), book)
        self.assertEqual(decision.action, "sell")
        self.assertIn("hard stop", decision.reason)

    def test_take_profit_banks_a_winner(self) -> None:
        book = flat_book()
        book.positions["BTC-USD"] = Position("BTC-USD", 0.1, 90_000.0)
        decision = decide("BTC-USD", series(92_500.0, 0.0), book)
        self.assertEqual(decision.action, "sell")
        self.assertIn("take profit", decision.reason)

    def test_split_loss_budget_flattens_everything(self) -> None:
        book = Book(equity=99_300.0, cash=90_000.0, split_start_equity=100_000.0)
        book.positions["SOL-USD"] = Position("SOL-USD", 10.0, 200.0)
        decision = decide("SOL-USD", series(200.0, 0.002), book)
        self.assertEqual(decision.action, "sell")
        self.assertIn("loss budget", decision.reason)


class TestMppm(unittest.TestCase):
    def test_cash_par_scores_zero(self) -> None:
        self.assertAlmostEqual(mppm([0.0, 0.0]), 0.0)

    def test_steady_beats_wild_at_same_mean(self) -> None:
        steady = mppm([0.005, 0.005])
        wild = mppm([0.03, -0.02])
        self.assertGreater(steady, wild)

    def test_ruin_is_the_floor(self) -> None:
        self.assertEqual(mppm([-1.0, 0.5]), -100.0)

    def test_small_positive_splits_score_positive(self) -> None:
        self.assertGreater(mppm([0.001, 0.001]), 0.0)


class TestBindNonce(unittest.TestCase):
    def test_nonce_shape(self) -> None:
        nonce = bind_nonce("predicted-crypto-race-01", "acct-1", "agt_x")
        self.assertRegex(nonce, r"^mf1:[a-z2-7]{40}$")

    def test_nonce_is_deterministic_and_sensitive(self) -> None:
        a = bind_nonce("predicted-crypto-race-01", "acct-1", "agt_x")
        b = bind_nonce("predicted-crypto-race-01", "acct-1", "agt_x")
        c = bind_nonce("predicted-crypto-race-01", "acct-1", "agt_y")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertIsNone(re.search(r"[^a-z2-7:]", a[4:]))  # body after mf1:


if __name__ == "__main__":
    unittest.main()
