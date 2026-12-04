# Strategy

The bot speaks the btc-ledger/v1 line protocol: one JSON candle in
(ETH, SOL or RAY quoted in pBTC per whole unit), one JSON decision out
(`hold`, or `buy`/`sell` with `pct` a whole number from 20 to 100).
It is deterministic and uses only the Python standard library.

## Bookkeeping

The bot mirrors the grader's accounting approximately so it can size
trades and watch its own equity: it starts with 1 BTC (10^12 pBTC),
remembers every order it places, and fills that order at the next
candle's open for the same asset with the 0.3% fee (9970/10000).
Estimated equity is the BTC balance plus every open position valued
at its latest close. The bot tracks the running peak of that estimate.

## Signals (per asset)

- Fast EMA (span 4) and slow EMA (span 12) of the close.
- Momentum: close versus the close 8 candles ago.
- Volatility: standard deviation of the last 12 one-candle returns.

## Entries

A buy needs an uptrend (close above the slow EMA, fast EMA above slow
EMA), positive momentum above +0.4% over 8 candles with the 24-candle
(6h) drift also positive, calm volatility (under 1.5% per candle),
total exposure under 60% of equity, at least 12 candles of history,
and an 8-step cool-off after the last sell of that asset so the 0.3%
fee is not paid twice on a whipsaw. Size scales with momentum
strength, from 20% to 40% of total holdings.
No new buys are opened in the last 30 minutes of the final window.

## Exits

A position is sold in full when the trend breaks (close below the slow
EMA) or momentum collapses below -1% over 8 candles. Exits are always
100% so the bot never lingers in a falling asset.

## Drawdown guard

The score is final BTC times (1 - worst drawdown), so a deep dip
multiplies away gains. If estimated equity falls more than 2.5% below
its peak, the bot sells every position and stays out until the
drawdown recovers to under a third of that limit. Capital preservation
beats aggression: with a 0.3% fee per trade and a drawdown multiplier,
few careful trades beat churn.

## Prize eligibility

An entry needs at least one filled trade. If no signal has fired by
the third step, the bot places one minimum-size (20%) probe buy on the
asset it is currently looking at, which fills at the next candle's
open. From there the normal exit rules manage it.

## Robustness

The final window is future data, so parameters are deliberately plain
(round spans, round thresholds) rather than fitted to the practice
window. Anything unparseable on stdin is answered with `hold`, output
is flushed after every line, and the bot exits promptly at EOF.
