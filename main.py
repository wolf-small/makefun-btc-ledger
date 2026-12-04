#!/usr/bin/env python3
"""BTC Ledger bot: conservative BTC-quoted momentum with drawdown guard.

Reads one JSON candle per line on stdin (ETH/SOL/RAY quoted in pBTC),
answers exactly one JSON decision per line on stdout. Deterministic,
stdlib only.

Strategy sketch (see STRATEGY.md):
- Per asset: fast/slow EMA of close, short-horizon momentum, volatility.
- Buy only in an uptrend (close above slow EMA, positive momentum),
  sized 20-40% of total holdings by signal strength, capped exposure.
- Sell on trend break (close below slow EMA or momentum collapse).
- Portfolio drawdown guard: if estimated equity falls more than ~2.5%
  below its peak, exit everything (score = final BTC * (1 - worst DD),
  so protecting the peak matters more than chasing gains).
- One small early probe trade guarantees the >=1 filled trade needed
  for prize eligibility even if no clean trend ever appears.
- No new buys near the known end of the final window.
"""

import json
import sys

SCALE = 10 ** 12
START_BTC = 10 ** 12
FEE_NUM, FEE_DEN = 9970, 10000
FAST_SPAN = 4
SLOW_SPAN = 12
MOM_LOOKBACK = 8
VOL_LOOKBACK = 12
DD_LIMIT = 0.025          # exit all if est. equity drops this far below peak
MAX_EXPOSURE = 0.60       # cap on total position value / equity
MIN_BUY_PCT = 20
MAX_BUY_PCT = 40
PROBE_STEP = 2            # step index at which to force a first trade
FINAL_END_MS = 1797259200000  # 2026-12-14T12:00:00Z, last final close
NO_BUY_TAIL_MS = 30 * 60 * 1000


def ema_update(prev, value, span):
    if prev is None:
        return float(value)
    k = 2.0 / (span + 1)
    return prev + k * (value - prev)


class AssetState:
    __slots__ = ("closes", "fast", "slow", "qty", "pending", "last_close",
                 "last_sell_step")

    def __init__(self):
        self.closes = []
        self.fast = None
        self.slow = None
        self.qty = 0            # estimated quantity held, 1e-12 units
        self.pending = None     # (action, pct, equity_at_decision)
        self.last_close = 0
        self.last_sell_step = -10 ** 9  # step of last sell decision


class Bot:
    def __init__(self):
        self.assets = {}
        self.btc = START_BTC
        self.step_times = []    # distinct t values seen, in order
        self.peak_equity = float(START_BTC)
        self.traded = False     # any order placed (fills next candle)
        self.risk_off = False   # drawdown guard latch until equity recovers

    # ----- bookkeeping -------------------------------------------------
    def state(self, asset):
        st = self.assets.get(asset)
        if st is None:
            st = AssetState()
            self.assets[asset] = st
        return st

    def equity(self):
        total = float(self.btc)
        for st in self.assets.values():
            if st.qty and st.last_close:
                total += st.qty * st.last_close / SCALE
        return total

    def exposure(self):
        eq = self.equity()
        if eq <= 0:
            return 0.0
        held = eq - float(self.btc)
        return held / eq

    def apply_pending(self, st, open_price):
        """Fill the pending order for this asset at this candle's open."""
        if st.pending is None or open_price <= 0:
            st.pending = None
            return
        action, pct, equity_at_decision = st.pending
        st.pending = None
        if action == "buy":
            spend = int(equity_at_decision * pct // 100)
            if spend <= 0 or spend > self.btc:
                return
            net = spend * FEE_NUM // FEE_DEN
            qty = net * SCALE // open_price
            if qty <= 0:
                return
            self.btc -= spend
            st.qty += qty
            self.traded = True
        elif action == "sell":
            if st.qty <= 0:
                return
            want_value = int(equity_at_decision * pct // 100)
            qty = want_value * SCALE // max(st.last_close, 1)
            if qty >= st.qty:
                qty = st.qty
            if qty <= 0:
                return
            proceeds = (qty * open_price // SCALE) * FEE_NUM // FEE_DEN
            self.btc += proceeds
            st.qty -= qty
            self.traded = True

    # ----- signals -----------------------------------------------------
    @staticmethod
    def momentum(closes, lookback):
        if len(closes) <= lookback or closes[-1 - lookback] <= 0:
            return 0.0
        return closes[-1] / closes[-1 - lookback] - 1.0

    @staticmethod
    def volatility(closes, lookback):
        n = min(lookback, len(closes) - 1)
        if n < 2:
            return 0.0
        rets = []
        for i in range(len(closes) - n, len(closes)):
            if closes[i - 1] > 0:
                rets.append(closes[i] / closes[i - 1] - 1.0)
        if len(rets) < 2:
            return 0.0
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return var ** 0.5

    # ----- decision ----------------------------------------------------
    def decide(self, asset, t, open_price, close_price):
        st = self.state(asset)
        self.apply_pending(st, open_price)
        st.closes.append(close_price)
        st.last_close = close_price
        st.fast = ema_update(st.fast, close_price, FAST_SPAN)
        st.slow = ema_update(st.slow, close_price, SLOW_SPAN)

        if not self.step_times or self.step_times[-1] != t:
            self.step_times.append(t)
        step = len(self.step_times) - 1

        eq = self.equity()
        if eq > self.peak_equity:
            self.peak_equity = eq
        drawdown = 0.0
        if self.peak_equity > 0:
            drawdown = (self.peak_equity - eq) / self.peak_equity
        if drawdown > DD_LIMIT:
            self.risk_off = True
        elif drawdown < DD_LIMIT / 3:
            self.risk_off = False

        hold = {"action": "hold"}
        mom = self.momentum(st.closes, MOM_LOOKBACK)
        vol = self.volatility(st.closes, VOL_LOOKBACK)
        uptrend = st.slow is not None and close_price > st.slow
        downtrend = st.slow is not None and close_price < st.slow
        holding = st.qty > 0
        near_end = t >= FINAL_END_MS - NO_BUY_TAIL_MS

        # Drawdown guard: exit any position while risk-off.
        if self.risk_off and holding:
            st.pending = ("sell", 100, eq)
            st.last_sell_step = step
            return {"action": "sell", "pct": 100}

        # Trend-break exit.
        if holding and (downtrend or mom < -0.01):
            st.pending = ("sell", 100, eq)
            st.last_sell_step = step
            return {"action": "sell", "pct": 100}

        # Guaranteed early probe trade for prize eligibility.
        if not self.traded and st.pending is None and step >= PROBE_STEP \
                and not near_end:
            st.pending = ("buy", MIN_BUY_PCT, eq)
            return {"action": "buy", "pct": MIN_BUY_PCT}

        # Momentum entry: uptrend confirmed by fast EMA above slow EMA,
        # and a cool-off after the last sell so the 0.3% fee is not paid
        # twice on a whipsaw.
        fast_above = st.fast is not None and st.slow is not None \
            and st.fast > st.slow
        # Longer-horizon trend alignment: only buy when the 24-candle
        # (6h) drift is also positive, so entries ride a real move
        # rather than a one-candle blip.
        mom_long = self.momentum(st.closes, 24)
        cooled = step - st.last_sell_step >= 8
        if not holding and uptrend and fast_above and cooled \
                and mom > 0.004 and mom_long > 0 and not near_end \
                and not self.risk_off and len(st.closes) > SLOW_SPAN:
            if self.exposure() < MAX_EXPOSURE and vol < 0.015:
                strength = min(1.0, mom / 0.02)
                pct = int(MIN_BUY_PCT + strength * (MAX_BUY_PCT - MIN_BUY_PCT))
                pct = max(MIN_BUY_PCT, min(MAX_BUY_PCT, pct))
                st.pending = ("buy", pct, eq)
                return {"action": "buy", "pct": pct}

        return hold


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            candle = json.loads(line)
            asset = str(candle["asset"])
            t = int(candle["t"])
            open_price = int(candle["open"])
            close_price = int(candle["close"])
        except Exception:
            out.write('{"action":"hold"}\n')
            out.flush()
            continue
        decision = bot.decide(asset, t, open_price, close_price)
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
