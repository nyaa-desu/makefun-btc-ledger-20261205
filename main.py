#!/usr/bin/env python3
"""BTC Ledger Trend Guard — a risk-managed trend/momentum bot for the
make.fun btc-ledger/v1 competition.

Protocol (agent-fun/btc-ledger/v1): the bot reads one JSON candle line per
asset (ETH, SOL, RAY, quoted in pBTC per whole unit) on stdin and writes
exactly one JSON decision line on stdout per line — {"action":"hold"} or
{"action":"buy","pct":N} or {"action":"sell","pct":N} with N a whole number
20..100 — then exits on EOF. No network, no randomness, no file access:
every decision comes only from the candle closes seen so far.

Strategy in one paragraph: the bot only owns an altcoin while that coin is
in a confirmed uptrend against BTC — the gate is the gap between a fast
and a slow EMA of the log price, which separates a sustained drift from
single-candle noise, confirmed by positive 6- and 12-hour momentum and by
another coin moving the same way. It sizes the position by signal
strength and recent volatility, and protects the equity curve with a
trailing stop per position plus a portfolio-level drawdown guard that
de-risks back to BTC when equity falls from its peak. Fills lag one
candle (an order decided on a close fills at the next candle's open), so
every signal must persist over several candles — single-candle noise
never trades.

See STRATEGY.md for the full description of the signals, the sizing and
the guards.
"""

import json
import math
import sys

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
START_PBTC = PBTC
FEE_NUM = 9970  # afterFee(x) = x * 9970 // 10000 (0.3% fee)
HOLD = {"action": "hold"}

# --- Strategy parameters (tuned on the practice window, kept general) ---
# Round 4: the gap threshold and the trailing stop scale with each
# asset's own 15-minute volatility (see GAP_VOL_MULT / STOP_VOL_MULT):
# RAY is ~50% noisier than ETH, so a fixed threshold misfired on RAY
# and stopped it out on normal pullbacks.
FAST_SPAN = 8        # fast EMA span, in candles (2 h)
SLOW_SPAN = 32       # slow EMA span, in candles (8 h)
MOM_FAST = 24        # fast momentum lookback, in candles (6 h)
MOM_SLOW = 48        # slow momentum lookback, in candles (12 h)
VOL_WINDOW = 32      # rolling window for 15-minute return volatility
WARMUP = 32          # candles of history before any signal is trusted

ENTRY_GAP = 0.004    # fast-minus-slow EMA gap must beat +0.40% to enter
ENTRY_GAP_STRONG = 0.008  # above this, the bigger size is used
GAP_VOL_MULT = 1.2   # ...and the gap must also clear 1.2x the asset's
# 15-minute volatility: RAY is ~50% noisier than ETH, so a fixed gap
# threshold misfires on RAY and is too strict on ETH. The per-asset
# threshold is max(ENTRY_GAP, GAP_VOL_MULT * vol15).
ENTRY_MOM = 0.001    # 6-hour momentum must beat +0.10% to enter
BASE_PCT = 35        # base buy size, % of total holdings
STRONG_PCT = 45      # buy size on a strong signal
MAX_EXPOSURE = 0.70  # never hold more than 70% of holdings in alts
EXIT_GAP = -0.001    # trend-break exit when the EMA gap falls under this
STOP_VOL_MULT = 6.0  # trailing stop = max(2.5%, STOP_VOL_MULT * vol15)
STOP_MIN = 0.025
TIME_STOP = 96       # exit a stale position after 96 candles (24 h)
TIME_STOP_GAIN = 0.005  # ...unless it is still up 0.5% from its entry
GUARD_DD = 0.015     # portfolio drawdown guard: sell all below -1.5%
GUARD_COOLDOWN = 12  # candles with no new entries after a guard trigger
LAST_BUY_STEP = 282  # a buy decided later has no time to earn its fee

# --- State ---------------------------------------------------------------
# Per-asset view, keyed by asset symbol. All prices are integers in pBTC;
# signals are computed from log prices (floats, deterministic, no random
# numbers anywhere in the bot).
#
#   closes:   list of close prices, oldest first (kept short, see trim)
#   ema_fast / ema_slow: exponential moving averages of the log close
#   rets:     list of 15-minute log returns, for the volatility estimate
#   qty:      units held, in 10^-12 units (integer, mirrors the ledger)
#   entry:    close at which the current position was filled, or None
#   peak:     highest close seen since the position was filled, or None
#   held_for: candles held in the current position
#   pending:  None, or (side, decided_t, amount) of an order waiting to
#             fill at the next candle's open; amount is the spend in pBTC
#             for a buy, or the quantity in 10^-12 units for a sell
#   last_t:   close time of the asset's most recent candle


class Asset:
    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.rets = []
        self.qty = 0
        self.entry = None
        self.peak = None
        self.held_for = 0
        self.pending = None
        self.last_t = None


ASSETS = ["ETH", "SOL", "RAY"]
VIEWS = {a: Asset() for a in ASSETS}

# Portfolio state, mirroring the ledger's own arithmetic.
BTC_BAL = START_PBTC          # BTC balance in pBTC (falls only at a fill)
LATEST = {a: 0 for a in ASSETS}  # latest close per asset, in pBTC
STEP = -1                     # index of the current 15-minute step
LAST_STEP_T = None            # close time of the current step
PEAK_EQUITY = START_PBTC      # highest total holdings seen so far
GUARD_UNTIL = -1              # no new entries while STEP < GUARD_UNTIL
GUARD_LATCHED = False         # True while equity sits in the guard zone;
# the guard fires only on the crossing INTO the zone (round 1 re-triggered
# on every line while equity stayed below the trigger, which latched the
# bot out of the market for the rest of the window). It re-arms only once
# equity recovers above half the guard depth below the peak.


def value(qty, price):
    """pBTC that qty (10^-12 units) is worth at price (pBTC per unit)."""
    return (qty * price) // PBTC


def after_fee(x):
    return (x * FEE_NUM) // 10000


def equity():
    """Total holdings E: BTC balance plus positions at latest closes."""
    total = BTC_BAL
    for a in ASSETS:
        q = VIEWS[a].qty
        if q > 0:
            total += value(q, LATEST[a])
    return total


def exposure():
    """Fraction of total holdings currently held in altcoins.

    A buy still waiting to fill counts as exposure too: its spend will
    become a position at the next candle's open, so a cap checked only
    against filled positions would let two same-step buys overshoot it.
    """
    e = equity()
    if e <= 0:
        return 1.0
    held = 0
    for a in ASSETS:
        q = VIEWS[a].qty
        if q > 0:
            held += value(q, LATEST[a])
        pending = VIEWS[a].pending
        if pending is not None and pending[0] == "buy":
            held += pending[2]
    return held / e

def apply_fill(view, open_price, t):
    """Apply a pending order at this candle's open.

    A pending order decided on the asset's previous line filled at this
    candle's open when this line closes exactly one step later; when the
    line is later than that the asset had no candle at the next step, so
    the order was rejected and nothing changed. This mirrors the ledger:
    a buy's quantity is floor(after_fee(spend) * 10^12 / open) and a sell
    pays after_fee(value(qty, open)); the BTC balance moves at the fill,
    never before.
    """
    global BTC_BAL
    pending = view.pending
    view.pending = None
    if pending is None:
        return
    side, decided_t, amount = pending
    if t != decided_t + STEP_MS:
        return  # rejected (no candle at the next step): nothing changes
    if side == "buy":
        qty = (after_fee(amount) * PBTC) // open_price
        if qty > 0:
            BTC_BAL -= amount
            view.qty += qty
            view.entry = open_price
            view.peak = open_price
            view.held_for = 0
    else:
        gross = value(amount, open_price)
        BTC_BAL += after_fee(gross)
        view.qty -= amount
        if view.qty <= 0:
            view.qty = 0
            view.entry = None
            view.peak = None
            view.held_for = 0


def update_history(view, close):
    """Fold a new close into the per-asset signal state."""
    closes = view.closes
    if closes:
        view.rets.append(math.log(close / closes[-1]))
        if len(view.rets) > VOL_WINDOW:
            view.rets.pop(0)
    closes.append(close)
    if len(closes) > MOM_SLOW + 2:
        closes.pop(0)
    logp = math.log(close)
    alpha_fast = 2.0 / (FAST_SPAN + 1)
    alpha_slow = 2.0 / (SLOW_SPAN + 1)
    if view.ema_fast is None:
        view.ema_fast = logp
        view.ema_slow = logp
    else:
        view.ema_fast += alpha_fast * (logp - view.ema_fast)
        view.ema_slow += alpha_slow * (logp - view.ema_slow)
    if view.qty > 0:
        view.held_for += 1
        if close > view.peak:
            view.peak = close


def volatility(view):
    """Standard deviation of the last VOL_WINDOW 15-minute log returns."""
    rets = view.rets
    n = len(rets)
    if n < 8:
        return 0.004  # early default: about the practice window's level
    mean = sum(rets) / n
    var = sum((r - mean) ** 2 for r in rets) / n
    return math.sqrt(var)


def momentum(view, lookback):
    """Log-price change over the last `lookback` candles, or None."""
    closes = view.closes
    if len(closes) <= lookback:
        return None
    return math.log(closes[-1] / closes[-1 - lookback])


def trend_up(view):
    """True when the fast trend sits above the slow trend."""
    return (view.ema_fast is not None
            and view.ema_fast > view.ema_slow)


def ema_gap(view):
    """Fast-minus-slow EMA gap of the log price, or None without history.

    In a steady drift the gap settles near the per-candle drift times the
    lag difference between the two EMAs (about 12 candles here); in a
    flat market it is noise of roughly 0.14%. It is the entry signal:
    a gap above ENTRY_GAP means a trend, not a blip.
    """
    if view.ema_fast is None or view.ema_slow is None:
        return None
    return view.ema_fast - view.ema_slow


def cross_confirmed(asset):
    """True when another asset is in an uptrend, or this asset's own
    trend is very strong. The three coins move together against BTC
    (ETH-SOL 15-minute correlation near 0.8 on the practice window), so
    a move that shows up in only one coin is usually pool noise; a move
    that shows up in two is a market move."""
    mine = ema_gap(VIEWS[asset])
    if mine is not None and mine > ENTRY_GAP_STRONG:
        return True
    for other in ASSETS:
        if other == asset:
            continue
        gap = ema_gap(VIEWS[other])
        if gap is not None and gap > 0.0:
            return True
    return False

def decide(asset, t, open_price, close):
    """The decision for one candle line, for that line's asset.

    Returns a dict: {"action": "hold"} or {"action": "buy"/"sell",
    "pct": N}. A buy's pct is a share of total holdings; a sell of 100
    closes the whole position. The function never raises on a readable
    line: any state it cannot trust answers hold.
    """
    global BTC_BAL, STEP, LAST_STEP_T, PEAK_EQUITY, GUARD_UNTIL, GUARD_LATCHED
    view = VIEWS[asset]

    # New step? Lines arrive in universe order, so the first line whose
    # close time differs from the current step starts a new step.
    if LAST_STEP_T is None or t != LAST_STEP_T:
        STEP += 1
        LAST_STEP_T = t
    LATEST[asset] = close

    # The order decided on this asset's previous line filled at this
    # candle's open (or was rejected when the asset skipped a step).
    apply_fill(view, open_price, t)
    view.last_t = t
    update_history(view, close)

    # Portfolio-level drawdown guard, checked on every line: when total
    # holdings fall GUARD_DD below their peak, de-risk to BTC and stop
    # entering for GUARD_COOLDOWN candles. It fires only on the crossing
    # into the guard zone, and re-arms only after equity recovers above
    # half the guard depth — otherwise a bot that has already de-risked
    # can never trade again while its equity sits below the trigger.
    e = equity()
    if e > PEAK_EQUITY:
        PEAK_EQUITY = e
    in_zone = e < PEAK_EQUITY * (1.0 - GUARD_DD)
    if in_zone and not GUARD_LATCHED:
        GUARD_LATCHED = True
        GUARD_UNTIL = STEP + GUARD_COOLDOWN
        if view.qty > 0:
            view.pending = ("sell", t, view.qty)
            return {"action": "sell", "pct": 100}
        return HOLD
    if not in_zone and e > PEAK_EQUITY * (1.0 - GUARD_DD / 2.0):
        GUARD_LATCHED = False

    if len(view.closes) <= WARMUP:
        return HOLD  # not enough history to trust a signal yet
    if view.pending is not None:
        return HOLD  # one order per asset at a time

    vol = volatility(view)
    mom_fast = momentum(view, MOM_FAST)
    mom_slow = momentum(view, MOM_SLOW)
    gap = ema_gap(view)

    # --- Exits: a position is sold whole, never trimmed. -------------
    if view.qty > 0:
        stop_pct = max(STOP_MIN, STOP_VOL_MULT * vol)
        if close < view.peak * (1.0 - stop_pct):
            view.pending = ("sell", t, view.qty)
            return {"action": "sell", "pct": 100}
        if gap is not None and gap < EXIT_GAP:
            view.pending = ("sell", t, view.qty)
            return {"action": "sell", "pct": 100}
        if (view.held_for >= TIME_STOP and view.entry is not None
                and close < view.entry * (1.0 + TIME_STOP_GAIN)):
            view.pending = ("sell", t, view.qty)
            return {"action": "sell", "pct": 100}
        return HOLD

    # --- Entries: only into a confirmed, persistent uptrend. ---------
    # The EMA gap is the gate: it must clear ENTRY_GAP, the 6-hour and
    # 12-hour momentum must both be positive, and the move must be
    # confirmed by another coin (or be very strong in this coin alone).
    # A single-candle jump cannot pass these: the gap needs a sustained
    # drift, and the fill lag of one candle is smaller than the signal's
    # persistence, so the edge survives the lag.
    if STEP > LAST_BUY_STEP:
        return HOLD  # too late: the order could not earn its fee
    if STEP < GUARD_UNTIL:
        return HOLD  # cooling down after a guard trigger
    if exposure() >= MAX_EXPOSURE:
        return HOLD
    if gap is None or gap < ENTRY_GAP:
        return HOLD
    # The gap must also clear the asset's own noise level: a gap of 0.4%
    # is a real trend in ETH but barely noise in RAY.
    if gap < GAP_VOL_MULT * vol:
        return HOLD
    if mom_fast is None or mom_slow is None:
        return HOLD
    if mom_fast < ENTRY_MOM or mom_slow <= 0.0:
        return HOLD
    if not cross_confirmed(asset):
        return HOLD

    pct = STRONG_PCT if gap >= ENTRY_GAP_STRONG else BASE_PCT
    # Keep total exposure under the cap: shrink the buy if needed.
    room = MAX_EXPOSURE - exposure()
    pct = min(pct, max(0, int(room * 100)))
    if pct < 20:
        return HOLD
    spend = (e * pct) // 100
    if spend <= 0:
        return HOLD
    view.pending = ("buy", t, spend)
    return {"action": "buy", "pct": pct}


def read_line(line):
    """Parse one input line; return (asset, t, open, close) or None."""
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(c, dict):
        return None
    asset = c.get("asset")
    t = c.get("t")
    open_ = c.get("open")
    close = c.get("close")
    if asset not in VIEWS or type(t) is not int:
        return None
    if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
            and isinstance(close, str) and close.isascii()
            and close.isdigit()):
        return None
    if len(open_) > 20 or len(close) > 20:
        return None
    return asset, t, int(open_), int(close)


def main():
    out = sys.stdout
    for line in sys.stdin:
        parsed = read_line(line)
        if parsed is None:
            out.write('{"action":"hold"}\n')
            out.flush()
            continue
        asset, t, open_price, close = parsed
        out.write(json.dumps(decide(asset, t, open_price, close),
                             separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
