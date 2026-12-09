#!/usr/bin/env python3
"""BTC Ledger bot: trend-following across ETH, SOL, RAY quoted in BTC.

Reads one JSON candle line per asset per 15-minute step on stdin and answers
exactly one decision line per candle on stdout. The bot keeps an exact
replica of the contest ledger (integer pBTC math, fills at the next candle's
open, 0.3% fee) so its sizing decisions use the same total-holdings figure
the grader uses.

Strategy: per-asset momentum versus BTC. An asset earns a target weight only
while its lookback return is positive; the risk budget is split equally
among the assets that are "on". Rebalances happen only when the gap between
target and current weight reaches the 20% minimum trade size, which keeps
fee churn low. An equity drawdown brake flattens everything to BTC when the
equity curve falls too far below its peak, because the score multiplies the
final BTC by (1 - worst drawdown).
"""

import sys
import json

ASSETS = ("ETH", "SOL", "RAY")
SCALE = 10 ** 12
FEE_NUM = 9970
FEE_DEN = 10000

# Strategy parameters (tuned on the practice window, see STRATEGY.md).
LOOKBACK = 88          # candles per asset for the momentum return (22 hours)
ON_THRESHOLD = 0.0075  # lookback return above this turns an asset on
OFF_THRESHOLD = -0.005  # lookback return below this turns an asset off
RISK_BUDGET = 90       # percent of equity split among the assets that are on
MAX_PER_ASSET = 50     # cap on one asset's target weight, percent
MIN_TRADE = 20         # contest minimum trade size, percent of equity
REBALANCE_BAND = 20    # only trade when the weight gap reaches this, percent
BRAKE_DRAWDOWN = 0.06  # equity fall from peak that triggers the brake
BRAKE_COOLDOWN = 32    # steps the brake stays engaged after triggering


def value(qty, price):
    return (qty * price) // SCALE


class Ledger:
    """Exact replica of the contest ledger, from the bot's own view."""

    def __init__(self):
        self.btc = SCALE  # 1 BTC in pBTC
        self.qty = {a: 0 for a in ASSETS}
        self.latest_close = {a: 0 for a in ASSETS}
        # Orders decided on the previous step, waiting to fill or die:
        # dicts with asset, side, spend (buy) or amount_qty (sell).
        self.pending = []

    def equity(self):
        e = self.btc
        for a in ASSETS:
            if self.qty[a] and self.latest_close[a]:
                e += value(self.qty[a], self.latest_close[a])
        return e

    def fill_pending_for(self, asset, open_price):
        """Fill (at this candle's open) every pending order for one asset."""
        still = []
        for o in self.pending:
            if o["asset"] != asset:
                still.append(o)
                continue
            if o["side"] == "buy":
                spend = o["spend"]
                qty = ((spend * FEE_NUM // FEE_DEN) * SCALE) // open_price
                if qty > 0:
                    self.qty[asset] += qty
                    self.btc -= spend
                # A buy whose quantity floors to 0 is rejected, takes no BTC.
            else:
                qty = min(o["amount_qty"], self.qty[asset])
                if qty > 0:
                    proceeds = (value(qty, open_price) * FEE_NUM) // FEE_DEN
                    self.qty[asset] -= qty
                    self.btc += proceeds
        self.pending = still

    def begin_step(self, step_index):
        """Keep only orders decided on the previous step: they fill at this
        step's opens. Orders older than that are dead — their asset had no
        candle at the step where they would have filled."""
        self.pending = [o for o in self.pending if o["step"] == step_index - 1]

    def decide_buy(self, asset, pct, step_index):
        e = self.equity()
        spend = (e * pct) // 100
        reserved = sum(o["spend"] for o in self.pending if o["side"] == "buy")
        if spend <= 0 or spend > self.btc - reserved:
            return False
        self.pending.append(
            {"asset": asset, "side": "buy", "spend": spend,
             "step": step_index})
        return True

    def decide_sell(self, asset, pct, step_index):
        if self.qty[asset] <= 0 or self.latest_close[asset] <= 0:
            return False
        e = self.equity()
        amount = ((e * pct) // 100 * SCALE) // self.latest_close[asset]
        if amount <= 0:
            return False
        self.pending.append(
            {"asset": asset, "side": "sell", "amount_qty": amount,
             "step": step_index})
        return True


class Bot:
    def __init__(self):
        self.ledger = Ledger()
        self.closes = {a: [] for a in ASSETS}
        self.on = {a: False for a in ASSETS}
        self.step_t = None
        self.peak_equity = SCALE
        self.brake_until_step = -1
        self.step_index = -1

    def targets(self):
        on_assets = [a for a in ASSETS if self.on[a]]
        if not on_assets or self.step_index <= self.brake_until_step:
            return {a: 0 for a in ASSETS}
        share = min(RISK_BUDGET // len(on_assets), MAX_PER_ASSET)
        return {a: (share if a in on_assets else 0) for a in ASSETS}

    def on_line(self, line):
        msg = json.loads(line)
        asset = msg["asset"]
        if asset not in ASSETS:
            return {"action": "hold"}
        t = msg["t"]
        open_price = int(msg["open"])
        close_price = int(msg["close"])

        if self.step_t is None or t != self.step_t:
            # A new step begins. First mark the finished step's equity (at
            # its closes, still the latest closes on the ledger) for the
            # peak and the drawdown brake, then age the pending orders.
            if self.step_t is not None:
                e = self.ledger.equity()
                if e > self.peak_equity:
                    self.peak_equity = e
                if e < self.peak_equity * (1.0 - BRAKE_DRAWDOWN):
                    self.brake_until_step = self.step_index + BRAKE_COOLDOWN
            self.step_t = t
            self.step_index += 1
            self.ledger.begin_step(self.step_index)

        # This asset's pending orders fill at this candle's open, before
        # the decision for this candle.
        self.ledger.fill_pending_for(asset, open_price)
        self.ledger.latest_close[asset] = close_price
        self.closes[asset].append(close_price)

        # Momentum state with hysteresis.
        hist = self.closes[asset]
        if len(hist) > LOOKBACK:
            r = hist[-1] / hist[-1 - LOOKBACK] - 1.0
            if r > ON_THRESHOLD:
                self.on[asset] = True
            elif r < OFF_THRESHOLD:
                self.on[asset] = False

        e = self.ledger.equity()
        if e <= 0:
            return {"action": "hold"}
        weight = 0.0
        if self.ledger.qty[asset] and close_price:
            weight = 100.0 * value(self.ledger.qty[asset], close_price) / e
        target = self.targets()[asset]
        gap = target - weight
        if gap >= REBALANCE_BAND:
            pct = max(MIN_TRADE, min(100, int(round(gap))))
            if self.ledger.decide_buy(asset, pct, self.step_index):
                return {"action": "buy", "pct": pct}
        elif -gap >= REBALANCE_BAND:
            pct = max(MIN_TRADE, min(100, int(round(-gap))))
            if self.ledger.decide_sell(asset, pct, self.step_index):
                return {"action": "sell", "pct": pct}
        return {"action": "hold"}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            answer = bot.on_line(line)
        except Exception:
            # Any unexpected input degrades to a hold: an unanswered line
            # would fail the whole run, a wrong decision never does.
            answer = {"action": "hold"}
        out.write(json.dumps(answer, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
