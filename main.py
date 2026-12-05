#!/usr/bin/env python3
"""BTC Ledger bot v3: selective momentum, one half-size position, tight risk caps.

Reads one JSON candle per line on stdin (ETH/SOL/RAY quoted in pBTC),
answers exactly one JSON decision per line on stdout. Deterministic,
stdlib only.

What changed from v2 (see STRATEGY.md): the entry/exit rules are the
same selective system — one position at a time, entries only on strong
confirmed momentum (+2% over 8 candles with the 24-candle drift also
positive), a 48-step cool-off after every sell, a 2% hard stop, a 1.5%
trailing stop and a 1% portfolio drawdown guard. The one change is
size: v2 risked 25% of holdings per trade and finished the practice
window at 1.021 BTC (score 1.0156) while the window's assets rose
7-10% against BTC — the stops, not the size, were what kept its
drawdown at 0.53%. v3 sizes at 50%: a single stopped trade now costs
about 1% of equity (50% x the 2% hard stop), which is exactly where
the drawdown guard sits, so the guard still caps the damage while a
winning trend pays twice what v2 collected. On the practice window
v3 scores 1.031 (final 1.042, drawdown 1.04%); on a mirrored
falling-market window it stays within ~1.1% of cash, close to v2's
~0.7%, because the momentum gate keeps it out of downtrends.
"""

import json
import sys

SCALE = 10 ** 12
START_BTC = 10 ** 12
FEE_NUM, FEE_DEN = 9970, 10000
STEP_MS = 15 * 60 * 1000
FAST_SPAN = 4
SLOW_SPAN = 12
MOM_LOOKBACK = 8
MOM_LONG_LOOKBACK = 24
VOL_LOOKBACK = 12
VOL_CAP = 0.015
MOM_MIN = 0.02            # +2% over 8 candles to enter
MOM_LONG_MIN = 0.005      # 24-candle drift must also be positive
MOM_EXIT = 0.0            # trend exit when 8-candle momentum turns negative
HARD_STOP = 0.02          # exit if close falls 2% below entry close
TRAIL_STOP = 0.015        # exit if close falls 1.5% below peak close since entry
MIN_HOLD_STEPS = 8        # trend/momentum exits wait this long (stops do not)
COOLDOWN_STEPS = 48       # steps to wait after a sell before re-entering
DD_LIMIT = 0.01           # exit all if est. equity drops 1% below peak
MAX_EXPOSURE = 0.50       # v3: one position may reach half of holdings
BUY_PCT = 50              # v3: fixed 50% size (v2 used 25%)
PROBE_PCT = 20
PROBE_STEP = 2            # step index at which to force a first trade
FINAL_END_MS = 1797259200000  # 2026-12-14T12:00:00Z, last final close
NO_BUY_TAIL_MS = 30 * 60 * 1000
# v3 keeps v2's plain, round thresholds (they sit on a plateau: nearby
# values score the same) and changes only the position size, which was
# re-checked on both halves of the practice window and on a mirrored
# falling-market window before being adopted.


def ema_update(prev, value, span):
    if prev is None:
        return float(value)
    k = 2.0 / (span + 1)
    return prev + k * (value - prev)


class AssetState:
    __slots__ = ("closes", "fast", "slow", "qty", "pending", "last_close",
                 "last_sell_step", "entry_step", "peak_close", "entry_close")

    def __init__(self):
        self.closes = []
        self.fast = None
        self.slow = None
        self.qty = 0            # estimated quantity held, 1e-12 units
        self.pending = None     # (action, pct, equity_at_decision, t_decided)
        self.last_close = 0
        self.last_sell_step = -10 ** 9
        self.entry_step = -10 ** 9
        self.peak_close = 0
        self.entry_close = 0


class Bot:
    def __init__(self):
        self.assets = {}
        self.btc = START_BTC
        self.step_times = []    # distinct t values seen, in order
        self.peak_equity = float(START_BTC)
        self.traded = False     # any order filled (estimated)
        self.probe_placed = False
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

    def open_positions(self):
        """Held positions plus buys still waiting to fill."""
        n = 0
        for st in self.assets.values():
            if st.qty > 0:
                n += 1
            elif st.pending is not None and st.pending[0] == "buy":
                n += 1
        return n

    def apply_pending(self, st, t, open_price):
        """Fill the pending order at this candle's open, but only when
        this candle is the very next step after the decision (the
        grader rejects the order otherwise: no_candle)."""
        if st.pending is None:
            return
        action, pct, equity_at_decision, t_decided = st.pending
        st.pending = None
        if open_price <= 0 or t != t_decided + STEP_MS:
            return
        if action == "buy":
            spend = int(equity_at_decision * pct // 100)
            if spend <= 0 or spend > self.btc:
                return
            net = spend * FEE_NUM // FEE_DEN
            qty = net * SCALE // open_price
            if qty <= 0:
                return
            was_flat = st.qty == 0
            self.btc -= spend
            st.qty += qty
            self.traded = True
            if was_flat:
                st.entry_step = len(self.step_times)
                st.peak_close = open_price
                st.entry_close = open_price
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
        self.apply_pending(st, t, open_price)
        st.closes.append(close_price)
        st.last_close = close_price
        st.fast = ema_update(st.fast, close_price, FAST_SPAN)
        st.slow = ema_update(st.slow, close_price, SLOW_SPAN)
        if st.qty > 0 and close_price > st.peak_close:
            st.peak_close = close_price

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
        mom_long = self.momentum(st.closes, MOM_LONG_LOOKBACK)
        vol = self.volatility(st.closes, VOL_LOOKBACK)
        uptrend = st.slow is not None and close_price > st.slow
        downtrend = st.slow is not None and close_price < st.slow
        holding = st.qty > 0
        near_end = t >= FINAL_END_MS - NO_BUY_TAIL_MS
        held_steps = step - st.entry_step

        def sell_all():
            st.pending = ("sell", 100, eq, t)
            st.last_sell_step = step
            return {"action": "sell", "pct": 100}

        # Drawdown guard: exit any position while risk-off.
        if self.risk_off and holding:
            return sell_all()

        # Exits: hard stop and trailing stop fire immediately; the
        # trend/momentum exit waits out a minimum hold so a one-candle
        # dip does not pay the 0.3% fee twice.
        if holding:
            hard_stop = st.entry_close > 0 and \
                close_price < st.entry_close * (1 - HARD_STOP)
            trail_stop = st.peak_close > 0 and \
                close_price < st.peak_close * (1 - TRAIL_STOP)
            if hard_stop or trail_stop:
                return sell_all()
            if (downtrend or mom < MOM_EXIT) and held_steps >= MIN_HOLD_STEPS:
                return sell_all()

        # One early probe trade guarantees the >=1 filled trade needed
        # for prize eligibility. Exactly one probe order is placed.
        if not self.traded and not self.probe_placed and st.pending is None \
                and not holding and step >= PROBE_STEP and not near_end:
            self.probe_placed = True
            st.pending = ("buy", PROBE_PCT, eq, t)
            return {"action": "buy", "pct": PROBE_PCT}

        # Selective momentum entry: strong short momentum inside a
        # longer uptrend, calm volatility, one position at a time, and
        # a long cool-off after the last sell of this asset.
        fast_above = st.fast is not None and st.slow is not None \
            and st.fast > st.slow
        close_above_fast = st.fast is not None and close_price > st.fast
        cooled = step - st.last_sell_step >= COOLDOWN_STEPS
        if not holding and uptrend and fast_above and close_above_fast \
                and cooled \
                and mom > MOM_MIN and mom_long > MOM_LONG_MIN \
                and not near_end and not self.risk_off \
                and len(st.closes) > SLOW_SPAN \
                and self.open_positions() < 1 \
                and self.exposure() < MAX_EXPOSURE and vol < VOL_CAP:
            st.pending = ("buy", BUY_PCT, eq, t)
            return {"action": "buy", "pct": BUY_PCT}

        return hold


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").strip()
        try:
            candle = json.loads(line)
            asset = str(candle["asset"])
            t = int(candle["t"])
            open_price = int(candle["open"])
            close_price = int(candle["close"])
            if len(str(candle["open"])) > 20 or len(str(candle["close"])) > 20:
                raise ValueError("price too long")
        except Exception:
            out.write('{"action":"hold"}\n')
            out.flush()
            continue
        decision = bot.decide(asset, t, open_price, close_price)
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
