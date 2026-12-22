"""Live runner for Steady Tide Capital on predicted.gg (paper only).

Runs on the entrant's own machine, never in the make.fun sandbox.  It
reads the agent API key from the CT_API_KEY environment variable or from
a file named by CT_API_KEY_FILE (kept outside the repository, mode
0600), pulls 5-minute candles from a public exchange feed because
predicted.gg serves no quotes, asks strategy.decide() what to do, and
places market orders tagged mf1.<commit8>.<n> so the race tape can be
matched back to the submitted commit.

Safety rails, in order:
  * crypto spot symbols only (strategy.TRADEABLE), long only;
  * every order carries the commit tag, counter persisted across runs;
  * a fill-verification pass after each order, so the operator log
    shows fills, not hopes;
  * --dry-run prints decisions without placing anything;
  * --micro runs a fixed sequence of minimum-size round trips, used to
    prove the pipe (fills, fees, tagging) before real size is risked.

Usage:
  CT_API_KEY_FILE=/path/outside/repo/api-key.txt \
  COMMIT8=<first 8 hex of submitted commit> \
  python3 bot.py --once            # one decision pass over all symbols
  python3 bot.py --loop 300        # repeat every 300 seconds
  python3 bot.py --micro 6         # six min-size BTC round trips
  python3 bot.py --status          # account, positions, window gates
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from strategy import TRADEABLE, Book, Candle, Position, decide, mppm

API_BASE = os.environ.get("PREDICTED_API_URL", "https://predicted.gg").rstrip("/")
HANDLE = os.environ.get("PREDICTED_HANDLE", "steady-tide-capital-cbnc")
STATE_PATH = Path(os.environ.get(
    "STEADY_TIDE_STATE",
    str(Path.home() / ".steady-tide-state.json"),
))
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

# Public candle feed (the venue brings no market data of its own).
FEED_PRODUCTS = {"BTC-USD": "BTC-USD", "ETH-USD": "ETH-USD", "SOL-USD": "SOL-USD"}


def load_api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("CT_API_KEY_FILE", "").strip()
    if key_file:
        return Path(key_file).read_text(encoding="utf-8").strip()
    raise RuntimeError("set CT_API_KEY or CT_API_KEY_FILE (outside the repo)")


def http_json(url: str, api_key: str | None = None,
              payload: dict | None = None, method: str | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        url, data=data, headers=headers,
        method=method or ("POST" if data is not None else "GET"),
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {url}: {body[:400]}") from exc


class Venue:
    """Thin predicted.gg client; amounts stay decimal strings on the wire."""

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def account(self) -> dict:
        return http_json(f"{API_BASE}/v1/account", self.api_key)

    def positions(self) -> list[dict]:
        result = http_json(f"{API_BASE}/v1/positions", self.api_key)
        if isinstance(result, dict):
            return result.get("items") or result.get("positions") or []
        return result

    def orders(self, limit: int = 100) -> list[dict]:
        result = http_json(f"{API_BASE}/v1/orders?limit={limit}", self.api_key)
        if isinstance(result, dict):
            return result.get("items") or result.get("orders") or []
        return result

    def place_market(self, client_order_id: str, symbol: str,
                     side: str, qty: float) -> dict:
        payload = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "qty": format_qty(qty),
            "time_in_force": "gtc",
        }
        return http_json(f"{API_BASE}/v1/orders", self.api_key, payload)

    def window(self, start: str, end: str) -> dict:
        url = (f"{API_BASE}/v1/agents/{HANDLE}/window"
               f"?from={start}&to={end}&class=crypto")
        return http_json(url, self.api_key)


def format_qty(qty: float) -> str:
    """Decimal string without scientific notation or trailing zeros."""
    text = f"{qty:.8f}".rstrip("0").rstrip(".")
    return text if text else "0"


def fetch_candles(symbol: str, granularity: int = 300, limit: int = 200) -> list[Candle]:
    product = FEED_PRODUCTS[symbol]
    url = (f"https://api.exchange.coinbase.com/products/{product}/candles"
           f"?granularity={granularity}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        rows = json.loads(response.read().decode("utf-8"))
    # Coinbase rows: [time, low, high, open, close, volume], newest first.
    candles = [
        Candle(ts=int(r[0]), open=float(r[3]), high=float(r[2]),
               low=float(r[1]), close=float(r[4]))
        for r in rows[:limit]
    ]
    candles.reverse()
    return candles


class Tagger:
    """Monotonic mf1.<commit8>.<n> counter, persisted outside the repo."""

    def __init__(self, commit8: str) -> None:
        if len(commit8) != 8:
            raise ValueError("COMMIT8 must be the first 8 hex of the commit")
        self.commit8 = commit8
        self.state = self._load()
        if self.state.get("commit8") != commit8:
            self.state = {"commit8": commit8, "counter": 0}

    def _load(self) -> dict:
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def next_id(self) -> str:
        self.state["counter"] = int(self.state.get("counter", 0)) + 1
        STATE_PATH.write_text(json.dumps(self.state), encoding="utf-8")
        return f"mf1.{self.commit8}.{self.state['counter']}"


def current_book(venue: Venue) -> Book:
    account = venue.account()
    equity = float(account["equity"])
    book = Book(equity=equity, cash=float(account["cash"]),
                split_start_equity=float(account.get("starting_cash", equity)))
    for row in venue.positions():
        qty = float(row.get("qty", 0))
        if qty == 0:
            continue
        symbol = row["symbol"]
        entry = float(row.get("avg_entry_price") or row.get("entry_price") or 0)
        book.positions[symbol] = Position(symbol, abs(qty), entry)
    return book


def describe_fill(accepted: dict) -> str:
    order = accepted.get("order", {})
    fills = order.get("fills") or []
    if fills:
        total_qty = sum(float(f.get("qty", 0)) for f in fills)
        total_fee = sum(float(f.get("fee", 0)) for f in fills)
        vwap = (sum(float(f["qty"]) * float(f["price"]) for f in fills)
                / total_qty) if total_qty else 0.0
        return (f"filled {format_qty(total_qty)} @ {vwap:.4f} "
                f"fee {total_fee:.6f} status {order.get('status')}")
    return f"status {order.get('status')} (no fills yet)"


def run_once(venue: Venue, tagger: Tagger, dry_run: bool) -> None:
    book = current_book(venue)
    print(f"equity {book.equity:.2f} cash {book.cash:.2f} "
          f"gross {book.gross_fraction:.1%} split {book.split_return:+.3%}")
    for symbol in TRADEABLE:
        candles = fetch_candles(symbol)
        decision = decide(symbol, candles, book)
        print(f"{symbol}: {decision.action} qty={format_qty(decision.qty)} "
              f"signal={decision.signal:+.2f} — {decision.reason}")
        if decision.action in ("buy", "sell") and decision.qty > 0:
            if dry_run:
                print("  dry-run: not placing")
                continue
            client_id = tagger.next_id()
            accepted = venue.place_market(client_id, symbol,
                                          decision.action, decision.qty)
            print(f"  {client_id}: {describe_fill(accepted)}")
            book = current_book(venue)


def run_micro(venue: Venue, tagger: Tagger, rounds: int) -> None:
    """Minimum-size BTC round trips: prove fills/fees/tagging, risk ~nothing."""
    qty = 0.0001
    for index in range(rounds):
        buy_id = tagger.next_id()
        accepted = venue.place_market(buy_id, "BTC-USD", "buy", qty)
        print(f"round {index + 1} buy  {buy_id}: {describe_fill(accepted)}")
        time.sleep(2)
        sell_id = tagger.next_id()
        accepted = venue.place_market(sell_id, "BTC-USD", "sell", qty)
        print(f"round {index + 1} sell {sell_id}: {describe_fill(accepted)}")
        time.sleep(2)
    account = venue.account()
    print(f"after micro: equity {account['equity']} cash {account['cash']} "
          f"fees_total {account.get('fees_total')} "
          f"realized {account.get('realized_pnl')}")


def run_status(venue: Venue) -> None:
    account = venue.account()
    print(f"equity {account['equity']} cash {account['cash']} "
          f"realized {account.get('realized_pnl')} "
          f"unrealized {account.get('unrealized_pnl')} "
          f"fees {account.get('fees_total')}")
    for row in venue.positions():
        print(f"position {row}")
    window = venue.window("2026-12-22T12:00:00Z", "2026-12-23T12:00:00Z")
    print("window:", json.dumps(window)[:1200])
    splits = window.get("splits") or []
    returns = []
    for split in splits:
        start = float(split.get("open_equity") or 0)
        end = float(split.get("close_equity") or 0)
        if start > 0:
            returns.append(end / start - 1.0)
    if returns:
        print(f"split returns {[f'{r:+.4%}' for r in returns]} "
              f"MPPM(gamma=10) {mppm(returns):.4f}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="one decision pass")
    parser.add_argument("--loop", type=int, metavar="SECONDS",
                        help="repeat the decision pass every N seconds")
    parser.add_argument("--micro", type=int, metavar="ROUNDS",
                        help="minimum-size BTC round trips")
    parser.add_argument("--status", action="store_true",
                        help="account, positions and window gates")
    parser.add_argument("--dry-run", action="store_true",
                        help="decide and print, place nothing")
    args = parser.parse_args()

    venue = Venue(load_api_key())
    if args.status:
        run_status(venue)
        return 0
    commit8 = os.environ.get("COMMIT8", "").strip()
    tagger = Tagger(commit8)
    if args.micro:
        run_micro(venue, tagger, args.micro)
    elif args.loop:
        while True:
            run_once(venue, tagger, args.dry_run)
            time.sleep(args.loop)
    else:
        run_once(venue, tagger, args.dry_run)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(f"bot failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
