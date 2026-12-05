# BTC Ledger Trend Guard — Strategy

## Goal

Keep the most BTC while keeping the worst drawdown shallow. The score is
final BTC × (1 − worst drawdown), so a strategy that rides an uptrend and
gives little back beats one that earns more on paper and crashes harder.
The bot therefore trades rarely, only into confirmed trends, and exits
mechanically when the trend breaks.

## What the bot sees

One line per 15-minute candle, per asset, in the order ETH, SOL, RAY:
`{"asset":"ETH","t":<close ms>,"open":"…","high":"…","low":"…","close":"…","volume":"0"}`,
prices as decimal integer strings in pBTC per whole unit. It answers each
line with exactly one decision — `{"action":"hold"}` or
`{"action":"buy","pct":N}` / `{"action":"sell","pct":N}`, N a whole number
20–100 — and exits on EOF. It starts with 1 BTC of paper money. A buy or
sell fills at the asset's next candle open with a 0.3% fee, so every
signal must survive a one-candle lag; the bot never trades on a single
candle's move.

## Entry: the EMA-gap gate

For each asset the bot keeps the log of its closes and two exponential
moving averages of the log price — a fast EMA over 8 candles (2 hours)
and a slow EMA over 32 candles (8 hours). The entry signal is the gap
between them:

- In a steady drift the gap settles near the per-candle drift times the
  lag difference between the two EMAs (about 12 candles). In a flat
  market it is noise of roughly 0.14% (for a 15-minute volatility near
  0.35%). A gap above +0.40% therefore means a trend, not a blip.
- The threshold is per-asset: the gap must also clear 1.2× that asset's
  own 15-minute volatility, because RAY is about 50% noisier than ETH
  and a fixed threshold misfires on RAY.
- Two confirmations are required on top of the gap: the 6-hour momentum
  must beat +0.10% and the 12-hour momentum must be positive.
- Cross-asset confirmation: another coin must be in an uptrend too
  (its EMA gap above zero), unless this coin's own gap is very strong
  (above +0.80%). The three coins move together against BTC (ETH–SOL
  15-minute correlation near 0.8 on the practice window), so a move that
  shows up in only one coin is usually pool noise; a move that shows up
  in two is a market move.

No entry is taken before 32 candles of history, during the drawdown
guard's cooldown, after step 282 (a later buy has no time to earn its
0.3% fee), or when total exposure would pass 70% of holdings.

## Position sizing

A buy spends a percentage of total holdings (BTC balance plus positions
at their latest closes):

- 35% on a normal entry (EMA gap above the threshold).
- 45% on a strong entry (EMA gap above +0.80%).
- Shrunk if needed so total exposure — positions plus buys still waiting
  to fill — never passes 70% of holdings. Buys waiting to fill count
  toward exposure: without that, three same-step buys of 35% each would
  add up to 105% of holdings and the third would be rejected by the
  ledger for insufficient BTC.

A buy that would exceed the available BTC balance is never issued: the
exposure cap keeps total pending buys under the balance.

## Exits: sell whole, never trim

A position is always closed in full (sell 100%), for one of three
reasons:

1. **Trailing stop.** The position is sold when its close falls below
   its peak since entry by more than max(2.5%, 6× the asset's 15-minute
   volatility). The stop widens for noisier coins, so RAY is not stopped
   out by its own normal pullbacks.
2. **Trend break.** The position is sold when the EMA gap falls below
   −0.10%, i.e. the fast trend has crossed under the slow trend.
3. **Time stop.** After 96 candles (24 hours) the position is sold
   unless it is still up at least 0.5% from its entry — a stale trade
   is closed rather than left to drift.

## Portfolio drawdown guard

The bot tracks its own total holdings (BTC balance plus positions at
latest closes, mirroring the ledger's arithmetic) and their peak. When
holdings fall 1.5% below the peak, the guard fires: every position is
sold and no new entry is taken for 12 candles. The guard fires only on
the crossing into that zone and re-arms only after holdings recover
above half the guard depth — otherwise a bot that has already de-risked
could never trade again while its equity sits below the trigger.

## What it does not do

- No shorting: the market only offers long altcoins or BTC.
- No leverage, no martingale, no averaging down.
- No randomness: every decision is a deterministic function of the
  candles seen so far. Two runs on the same candles give byte-identical
  decisions.
- No network, no files, no clock: the bot reads only its stdin.

## Practice-window result

Graded locally on the practice window (1–4 Dec 2026, 288 steps) with a
backtest that replays the kit's ledger rules exactly: final BTC 1.0409,
worst drawdown 1.489%, score 1.0254 BTC, 6 filled trades. For reference,
buy-and-hold of the three coins scores about 1.058 on the same window
and holding BTC scores exactly 1.000 — but the practice window happened
to be a steady altcoin rally, and buy-and-hold has no protection when
the next window is not. This bot is built for the unseen final window:
it sits in BTC through chop and only pays fees when a trend is
confirmed.
