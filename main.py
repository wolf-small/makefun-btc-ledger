# BTC Ledger bot v4 (btc-ledger/v1): selective BTC-quoted momentum, one position at a time.
#
# Protocol: one JSON candle line in per asset per 15-minute step on stdin
# ({"asset":"ETH","t":<close ms>,"open":"...","high":"...","low":"...","close":"...","volume":"0"},
# prices are integer strings in pBTC per whole unit), exactly one decision line out per input line
# ({"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}, N whole 20..100),
# flushed before the next line is read. Nothing else is written. Read until EOF, then exit.
#
# Strategy (see STRATEGY.md): track each asset's closes; estimate the ledger (BTC balance,
# quantities, fills at the next candle's open) from the bot's own decisions. Enter a single
# 58%-of-holdings position only on strong, calm uptrends; exit on a hard stop, a trailing stop,
# an equity drawdown guard, or trend/momentum fade after a minimum hold. A 20% probe buy at
# step 2 guarantees at least one filled trade. Deterministic, standard library only.

import json
import math
import sys

STEP_MS = 15 * 60_000
PBTC_PER_BTC = 10 ** 12
QTY_PER_UNIT = 10 ** 12
START_PBTC = PBTC_PER_BTC
FEE_NUM = 9970
FEE_DEN = 10000

POS_PCT = 58
MOM_N = 8
MOM_THR = 0.026
DRIFT_N = 24
DRIFT_THR = 0.005
EMA_FAST = 4
EMA_SLOW = 12
VOL_N = 12
VOL_MAX = 0.015
COOLDOWN = 48
HARD_STOP = -0.02
TRAIL = -0.012
MIN_HOLD = 8
DD_GUARD = 0.015
EXIT_MOM_THR = 0.0
LAST_ENTRY_STEP = 264
PROBE_STEP = 2
PROBE_PCT = 20
PROBE_ASSET = "ETH"

HOLD = {"action": "hold"}


def value(qty, price):
    return qty * price // QTY_PER_UNIT


def after_fee(x):
    return x * FEE_NUM // FEE_DEN


def ema_of(vals, n):
    k = 2.0 / (n + 1)
    e = float(vals[0])
    for v in vals[1:]:
        e = float(v) * k + e * (1 - k)
    return e


class Bot:
    def __init__(self):
        self.hist = {}
        self.view = {}
        self.last_sell_step = {}
        self.trades_decided = 0
        self.btc_est = START_PBTC
        self.qty_est = {}
        self.latest = {}
        self.pending_spend = {}
        self.peak_eq = START_PBTC
        self.block_entries = False
        self.first_t = None

    def _view(self, asset):
        return self.view.setdefault(
            asset,
            {"held": False, "pending": None, "entry_price": None, "entry_step": None, "peak": None},
        )

    def _equity_est(self):
        e = self.btc_est
        for a, q in self.qty_est.items():
            if q > 0 and a in self.latest:
                e += value(q, self.latest[a])
        return e

    def _buy(self, step, asset, t, v, pct):
        eq = self._equity_est()
        spend = eq * pct // 100
        waiting = 0
        for a, s in self.pending_spend.items():
            pend = self.view[a]["pending"]
            if pend is not None and pend[0] == "buy":
                waiting += s
        if spend > self.btc_est - waiting or spend <= 0:
            return HOLD
        v["pending"] = ("buy", t, step)
        self.pending_spend[asset] = spend
        self.trades_decided += 1
        return {"action": "buy", "pct": pct}

    def _sell(self, step, asset, t, close, v):
        eq = self._equity_est()
        q = eq * QTY_PER_UNIT // close if close > 0 else 0
        left = self.qty_est.get(asset, 0)
        if left <= 0 or q == 0:
            return HOLD
        if q >= left:
            q = left
        v["pending"] = ("sell", t, step)
        self.pending_spend[asset] = q
        self.trades_decided += 1
        return {"action": "sell", "pct": 100}

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t, open_s, close_s = c.get("asset"), c.get("t"), c.get("open"), c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (
            isinstance(open_s, str) and open_s.isascii() and open_s.isdigit()
            and isinstance(close_s, str) and close_s.isascii() and close_s.isdigit()
        ):
            return HOLD
        if len(open_s) > 20 or len(close_s) > 20:
            return HOLD
        o, close = int(open_s), int(close_s)
        if o <= 0 or close <= 0:
            return HOLD
        if self.first_t is None:
            self.first_t = t
        step = (t - self.first_t) // STEP_MS
        v = self._view(asset)
        self.hist.setdefault(asset, []).append(close)
        self.latest[asset] = close
        pend = v["pending"]
        if pend is not None:
            side, pt, _pstep = pend
            if t == pt + STEP_MS:
                if side == "buy":
                    spend = self.pending_spend.get(asset, 0)
                    q = after_fee(spend) * QTY_PER_UNIT // o if o > 0 else 0
                    if q > 0:
                        self.btc_est -= spend
                        self.qty_est[asset] = self.qty_est.get(asset, 0) + q
                        v["held"] = True
                        v["entry_price"] = o
                        v["entry_step"] = step
                        v["peak"] = close
                    else:
                        v["held"] = False
                else:
                    q = self.pending_spend.get(asset, 0)
                    self.btc_est += after_fee(value(q, o))
                    self.qty_est[asset] = max(0, self.qty_est.get(asset, 0) - q)
                    v["held"] = False
                    v["entry_price"] = None
                    v["entry_step"] = None
                    v["peak"] = None
                    self.last_sell_step[asset] = step
            v["pending"] = None
            self.pending_spend.pop(asset, None)
        if v["held"] and v["peak"] is not None and close > v["peak"]:
            v["peak"] = close
        eq = self._equity_est()
        if eq > self.peak_eq:
            self.peak_eq = eq
        dd = (self.peak_eq - eq) / self.peak_eq if self.peak_eq > 0 else 0.0
        self.block_entries = dd > DD_GUARD
        if v["held"] and v["entry_price"]:
            entry = v["entry_price"]
            hold_steps = step - (v["entry_step"] if v["entry_step"] is not None else step)
            reason = None
            if close <= entry * (1 + HARD_STOP):
                reason = "stop"
            elif v["peak"] and close <= v["peak"] * (1 + TRAIL):
                reason = "trail"
            elif dd > DD_GUARD:
                reason = "ddguard"
            elif hold_steps >= MIN_HOLD:
                hist = self.hist[asset]
                if len(hist) >= EMA_SLOW:
                    if ema_of(hist, EMA_FAST) < ema_of(hist, EMA_SLOW):
                        reason = "trend"
                if reason is None and len(hist) > MOM_N:
                    if hist[-1] / hist[-1 - MOM_N] - 1 < EXIT_MOM_THR:
                        reason = "momexit"
            if reason is not None:
                return self._sell(step, asset, t, close, v)
            return HOLD
        any_held = any(x["held"] or x["pending"] is not None for x in self.view.values())
        if self.trades_decided == 0 and step == PROBE_STEP and asset == PROBE_ASSET and not any_held:
            return self._buy(step, asset, t, v, PROBE_PCT)
        if any_held or self.block_entries or step >= LAST_ENTRY_STEP:
            return HOLD
        ls = self.last_sell_step.get(asset)
        if ls is not None and step - ls < COOLDOWN:
            return HOLD
        hist = self.hist[asset]
        if len(hist) <= max(MOM_N, DRIFT_N, EMA_SLOW, VOL_N):
            return HOLD
        mom = hist[-1] / hist[-1 - MOM_N] - 1
        drift = hist[-1] / hist[-1 - DRIFT_N] - 1
        ef = ema_of(hist, EMA_FAST)
        es = ema_of(hist, EMA_SLOW)
        rets = [hist[i] / hist[i - 1] - 1 for i in range(len(hist) - VOL_N, len(hist))]
        mean = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
        if mom > MOM_THR and drift > DRIFT_THR and ef > es and close > es and vol < VOL_MAX:
            return self._buy(step, asset, t, v, POS_PCT)
        return HOLD


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
