# Strategy

## v3 (current)

Same selective momentum system as v2, one change: **position size
25% → 50%** (MAX_EXPOSURE 0.25 → 0.50). v2's stops, not its size,
were what kept practice drawdown at 0.53%; the practice window's
assets rose 7–10% against BTC and v2 collected only 2.1%. At 50% a
single stopped trade costs ≈1% of equity (50% × the 2% hard stop),
which is exactly where the 1% drawdown guard sits, so the guard still
caps damage while winning trends pay double. Verified with an exact
replica of the grader (kit harness source, integer pBTC arithmetic;
the replica reproduces the server's v1 and v2 practice scores to the
last digit):

| window | v2 | v3 |
|---|---|---|
| practice (full) | 1.015582 | **1.031092** |
| first half | 0.997556 | 0.995003 |
| second half | 1.013168 | **1.027629** |
| mirrored (falling market) | 0.992574 | 0.989547 |

v3 final equity on practice: 1.0419 BTC, drawdown 1.04%, 8 trades.
The mirrored-window cost of the bigger size is ~0.3% — the momentum
gate keeps the bot in cash through downtrends. Thresholds were swept
one at a time (momentum gate, stops, cool-off, EMAs, vol cap, DD
guard): v2's values sit on a plateau, so only size changed. One
extra entry confirmation was added (close above the fast EMA); it
changes no practice decision. Two-position and 60–100% sizing
variants were tested and rejected (worse mirrored/half-window
balance).

## v2

The bot speaks the btc-ledger/v1 line protocol: one JSON candle in
(ETH, SOL or RAY quoted in pBTC per whole unit), one JSON decision out
(`hold`, or `buy`/`sell` with `pct` a whole number from 20 to 100).
It is deterministic and uses only the Python standard library.

## Bookkeeping

The bot mirrors the grader's accounting approximately so it can size
trades and watch its own equity: it starts with 1 BTC (10^12 pBTC),
remembers every order it places, and fills that order at the next
candle's open for the same asset with the 0.3% fee (9970/10000). A
pending order only counts as filled when the next candle for that
asset closes exactly one 15-minute step later; after a gap the grader
rejects the order (`no_candle`), so the bot drops it too. Estimated
equity is the BTC balance plus every open position valued at its
latest close. The bot tracks the running peak of that estimate, each
position's entry close and peak close since entry, and counts buys
still waiting to fill as open positions.

## Signals (per asset)

- Fast EMA (span 4) and slow EMA (span 12) of the close.
- Momentum: close versus the close 8 candles ago, and versus 24
  candles ago (6h drift).
- Volatility: standard deviation of the last 12 one-candle returns.

## Entries

The bot holds at most one position at a time, sized at a fixed 50%
of total holdings (v3; v2 used 25% — see the v3 note above). A buy needs all of: an uptrend (close above the
slow EMA and fast EMA above slow EMA), strong momentum (more than
+2% over 8 candles) with the 24-candle drift also above +0.5%, calm
volatility (under 1.5% per candle), at least 12 candles of history,
no other position open or pending, and a 48-step (12h) cool-off
after the last sell of that asset so the 0.3% fee is not paid twice
on a whipsaw. No new buys are opened in the last 30 minutes of the
final window.

## Exits

A position is sold in full when any of these fire:

- Hard stop: close falls 2% below the entry close.
- Trailing stop: close falls 1.5% below the peak close since entry.
- Trend break: close below the slow EMA, or 8-candle momentum turns
  negative — but only after a minimum hold of 8 steps, so a
  one-candle dip does not churn the fee. The stops above ignore the
  minimum hold.

## Drawdown guard

The score is final BTC times (1 - worst drawdown), so a deep dip
multiplies away gains. If estimated equity falls more than 1% below
its peak, the bot sells every position and stays out until the
drawdown recovers to under a third of that limit. With one 50%
position (v3), a single hard-stopped round trip costs about 1% of
equity — right at the guard — so the guard stays a backstop rather
than the main exit.

## Prize eligibility

An entry needs at least one filled trade. If no signal has fired by
the third step, the bot places exactly one minimum-size (20%) probe
buy on the asset it is currently looking at, which fills at the next
candle's open. From there the normal exit rules manage it.

## Why so selective

Version 1 traded 34 times on the practice window and finished at
0.973 BTC (score 0.946) — below holding cash — because the 0.3% fee
and whipsaw exits ate the trend. The practice window's assets rose
7-10% against BTC, so the loss was churn, not direction. This version
was tuned only with plain, round thresholds, checked on both halves
of the practice window separately (it must not win on one half by
luck), and stress-tested on a mirrored falling-market window where
it stays within about 0.5% of cash. It trades roughly a third as
often as v1. Anything unparseable on stdin is answered with `hold`,
output is flushed after every line, and the bot exits promptly at EOF.
