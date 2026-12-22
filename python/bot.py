"""Calm Harbor Momentum — live bot for predicted-crypto-race-02.

Strategy (lab judge direction): one directional position following the
4h/1h trend, exposure ~150% of equity, entry split into 5 tranches and
exit into 5 tranches (10 tagged fills from one decision), profit lock at
+0.8% of equity, hard stop at -0.4%, flat in cash by 03:45 WIB
(2026-12-22T20:45Z). Every race order carries client_order_id
mf1.<commit8>.<n>. Stdlib only; HTTP via curl (predicted.gg sits behind
a CDN that rejects bare urllib signatures).

Env: CT_API_KEY (agent key, never committed).
Usage: python3 python/bot.py --commit8 <8hex> [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

API = "https://api.predicted.gg"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
FLAT_BY = datetime(2026, 12, 22, 20, 45, tzinfo=timezone.utc)  # 03:45 WIB
EXIT_START = datetime(2026, 12, 22, 20, 35, tzinfo=timezone.utc)
EXPOSURE = 1.5          # fraction of equity
TRANCHES = 5
TARGET = 0.008          # +0.8% equity profit lock
STOP = -0.004           # -0.4% equity hard stop
SYMBOLS = ["SOL-USD", "BTC-USD"]


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, key: str | None = None, payload: dict | None = None) -> dict:
    cmd = ["curl", "-sS", "-m", "60", "-H", f"User-Agent: {UA}",
           "-H", "Accept: application/json"]
    if key:
        cmd += ["-H", f"Authorization: Bearer {key}"]
    if payload is not None:
        cmd += ["-X", "POST", "-H", "Content-Type: application/json",
                "-d", json.dumps(payload)]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if out.returncode != 0:
        raise RuntimeError(f"curl failed {url}: {out.stderr[:300]}")
    return json.loads(out.stdout)


def equity_of(account: dict) -> float:
    if account.get("equity"):
        return float(account["equity"])
    cash = float(account.get("cash") or 0)
    nmv = sum(float(d.get("net_market_value") or 0)
              for d in account.get("domains", []))
    return cash + nmv


def trend(symbol: str) -> tuple[float, float, float]:
    """Return (price, ret_1h, ret_4h) from Coinbase public 1h candles."""
    doc = http_json(
        f"https://api.exchange.coinbase.com/products/{symbol}/candles?granularity=3600")
    candles = sorted(doc, key=lambda c: c[0])  # [time, low, high, open, close, vol]
    closes = [float(c[4]) for c in candles]
    price = closes[-1]
    ret_1h = price / closes[-2] - 1 if len(closes) > 1 else 0.0
    ret_4h = price / closes[-5] - 1 if len(closes) > 4 else ret_1h
    return price, ret_1h, ret_4h


class Bot:
    def __init__(self, key: str, commit8: str, dry: bool) -> None:
        self.key, self.commit8, self.dry = key, commit8, dry
        self.seq = 0

    def order(self, symbol: str, side: str, qty: float) -> dict:
        self.seq += 1
        cid = f"mf1.{self.commit8}.{self.seq}"
        payload = {"client_order_id": cid, "symbol": symbol,
                   "asset_class": "crypto", "side": side, "type": "market",
                   "qty": f"{qty:.6f}", "time_in_force": "gtc"}
        if self.dry:
            log(f"DRY {side} {qty:.6f} {symbol} id={cid}")
            return {"order": {"status": "dry-run"}}
        resp = http_json(f"{API}/v1/orders", self.key, payload)
        order = resp.get("order", resp)
        log(f"{side} {qty:.6f} {symbol} id={cid} status={order.get('status')}")
        return resp

    def account(self) -> dict:
        return http_json(f"{API}/v1/account", self.key)

    def position_qty(self, symbol: str) -> float:
        doc = http_json(f"{API}/v1/positions", self.key)
        items = doc.get("positions", doc) if isinstance(doc, dict) else doc
        for item in items or []:
            if item.get("symbol") == symbol:
                return float(item.get("qty") or 0)
        return 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--commit8", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    key = os.environ.get("CT_API_KEY", "").strip()
    if not key and not args.dry_run:
        print("CT_API_KEY missing", file=sys.stderr)
        return 1
    bot = Bot(key, args.commit8, args.dry_run)

    start_equity = equity_of(bot.account()) if key else 100000.0
    log(f"start equity {start_equity:.2f}")

    # Pick instrument + direction from 4h/1h trend agreement.
    best = None
    for sym in SYMBOLS:
        price, r1, r4 = trend(sym)
        score = r4 + r1
        log(f"{sym} price={price:.4f} ret1h={r1:+.4%} ret4h={r4:+.4%}")
        if best is None or abs(score) > abs(best[1]):
            best = (sym, score, price)
    symbol, score, price = best
    direction = 1 if score >= 0 else -1
    log(f"chosen {symbol} direction={'long' if direction > 0 else 'short'}")

    notional = start_equity * EXPOSURE
    tranche_qty = notional / TRANCHES / price
    entry_side = "buy" if direction > 0 else "sell"
    exit_side = "sell" if direction > 0 else "buy"

    # Entry: 5 tranches.
    for i in range(TRANCHES):
        bot.order(symbol, entry_side, tranche_qty)
        if i < TRANCHES - 1 and not args.dry_run:
            time.sleep(20)

    if args.dry_run:
        for _ in range(TRANCHES):
            bot.order(symbol, exit_side, tranche_qty)
        log("dry-run complete: 5 entry + 5 exit tranches planned, no orders sent")
        return 0

    # Monitor until target / stop / exit window.
    reason = "time"
    while datetime.now(timezone.utc) < EXIT_START:
        time.sleep(30)
        eq = equity_of(bot.account())
        pnl = eq / start_equity - 1
        log(f"equity {eq:.2f} pnl {pnl:+.4%}")
        if pnl >= TARGET:
            reason = "target"
            break
        if pnl <= STOP:
            reason = "stop"
            break
    log(f"exiting: {reason}")

    # Exit: 5 tranches closing whatever position remains.
    for i in range(TRANCHES):
        qty = bot.position_qty(symbol)
        if abs(qty) < 1e-9:
            log("position flat")
            break
        part = abs(qty) / (TRANCHES - i)
        bot.order(symbol, exit_side, part)
        time.sleep(15)
    eq = equity_of(bot.account())
    log(f"final equity {eq:.2f} pnl {eq / start_equity - 1:+.4%} "
        f"orders={bot.seq} flat_by={FLAT_BY.isoformat()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
