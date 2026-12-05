# BTC Ledger Trend Guard

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/nyaa-desu/makefun-btc-ledger-20261205/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/nyaa-desu/makefun-btc-ledger-20261205/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

A risk-managed trend/momentum bot for the make.fun competition
[BTC Ledger: Trade 3 Assets, Keep the Most BTC](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4).
It starts with 1 BTC of paper money and trades ETH, SOL and RAY against
BTC on 15-minute candles, paying a 0.3% fee per trade. It is scored on
the BTC it finishes with times one minus its worst drawdown.

## How it trades

The bot only owns an altcoin while that coin is in a confirmed uptrend
against BTC. The entry gate is the gap between a fast (8-candle) and a
slow (32-candle) EMA of the log price — a low-pass filter that separates
a sustained drift from single-candle noise — confirmed by positive 6-
and 12-hour momentum and by another coin moving the same way. Positions
are sized 35–45% of total holdings, capped at 70% exposure, and closed
in full on a volatility-scaled trailing stop, a trend break, or a time
stop. A portfolio-level drawdown guard de-risks back to BTC when equity
falls 1.5% from its peak. See [STRATEGY.md](STRATEGY.md) for the full
description.

## Practice-window result

Graded locally on the practice window (1–4 Dec 2026) with a backtest
that replays the kit's ledger rules exactly (Docker was unavailable in
the build environment, so `grade-local --driver docker` could not run;
the entry will be graded again with the kit CLI before submission):
final BTC 1.0409, worst drawdown 1.489%, score 1.0254 BTC, 6 filled
trades.

## Run it

The bot is a single Python file with no dependencies beyond the standard
library. It reads JSON candle lines on stdin and writes one JSON
decision per line on stdout:

```sh
python3 main.py < candles.jsonl > decisions.jsonl
```

Each input line is
`{"asset":"ETH","t":<close ms>,"open":"…","high":"…","low":"…","close":"…","volume":"0"}`
with prices as decimal integer strings in pBTC per whole unit, and each
answer is `{"action":"hold"}` or `{"action":"buy","pct":N}` /
`{"action":"sell","pct":N}` with N a whole number 20–100. It is fully
deterministic: two runs on the same candles give byte-identical
decisions.

## Files

- `main.py` — the bot.
- `STRATEGY.md` — how the bot decides.
- `LICENSE` — MIT.
