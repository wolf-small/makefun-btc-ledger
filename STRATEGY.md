# Strategy — BTC Ledger bot v4

## Goal

Finish the 288-step replay with the most BTC after the drawdown penalty:
score = final BTC × (1 − worst drawdown). The bot trades ETH, SOL and RAY quoted in BTC,
pays 0.3% per fill, and must fill at least one trade of its own to rank for a prize.
Because the score multiplies by (1 − worst drawdown), the bot trades rarely and defensively:
few conviction entries, one position at a time, tight exits.

## Ledger estimate

The bot never sees its balance, so it mirrors the replay's arithmetic from its own decisions:
an order decided on an asset's candle fills at the open of that asset's next candle
(the next line for that asset closing exactly 15 minutes later); if that line is later,
the order was rejected and nothing changed. From the fill open it updates its estimated
BTC balance and quantities with the same integer formulas and 0.3% fee as the replay,
and marks equity at the latest closes. This estimate drives position sizing and the
drawdown guard.

## Entries

- **Probe:** at step 2, buy 20% of holdings in ETH if nothing has traded yet. This guarantees
  the required filled trade even if no conviction signal ever fires. The probe is then managed
  by the same exit rules as any position.
- **Conviction:** buy 58% of total holdings in one asset (never more than one open position
  across all assets) only when all of the following hold on that asset's closes:
  - momentum over 8 steps > +2.6%,
  - drift over 24 steps > +0.5%,
  - EMA(4) above EMA(12) and the close above EMA(12) (uptrend, price above trend),
  - volatility (population stdev of the last 12 step returns) < 1.5% (calm tape only).
- **Cooldown:** after a sell fills in an asset, wait 48 steps before entering that asset again.
- **Late window:** no new conviction entries from step 264 on (the last 24 steps); late entries
  pay two fees with too little time left to earn them back.

## Exits (sell 100% of the position)

Checked on every candle of the held asset, in order:

1. Hard stop: close at or below entry × 0.98 (−2%).
2. Trailing stop: close at or below the highest close since entry × 0.988 (−1.2%).
3. Drawdown guard: estimated equity more than 1.5% below its peak — exit, and block new
   entries while the drawdown persists.
4. After a minimum hold of 8 steps: trend exit when EMA(4) falls below EMA(12), or
   momentum exit when 8-step momentum turns negative.

## Tuning

Parameters were chosen on the practice window with a local replica of the ledger:
a plateau search around the previous version (position size, momentum/drift thresholds,
stop/trailing widths, cooldown), requiring the chosen point to beat the previous version
on both halves of the practice window and to stay defensive on an inverted-market stress
(prices reflected so the practice uptrend becomes a downtrend). The bot is deterministic
and uses only the Python standard library.
