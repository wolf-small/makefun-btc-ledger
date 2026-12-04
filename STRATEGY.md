# Strategy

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

The bot holds at most one position at a time, sized at a fixed 25%
of total holdings. A buy needs all of: an uptrend (close above the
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
drawdown recovers to under a third of that limit. With one 25%
position, a single bad round trip costs well under 1% of equity, so
the guard is a backstop rather than the main exit.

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
