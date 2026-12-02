"""Fresh Echo 4h -- dip-buying ladder for the BTC 4-hour scalp race.

Competition: btc-race-4h-20261201-1000 ($100, top 50 paid).
Race window: 240 one-minute bars. Guardrails: >= 20 trades, max drawdown <= 25%.
Dev gate: net PnL > $0 on the frozen 24h dev window (1440 bars).

Strategy -- per-lot dip-buying ladder, capital preservation first.
(The top-50 bar from the previous 4h race is a LOSS of only -$0.84:
only 49 of 5,592 entries finished positive, and #1 made just +$6.45
with max DD 0.84% on exactly 20 trades. So the objective is small
consistent gains with tight risk, not maximum PnL.)

- Entry: close >= DIP bps below the trailing 13-bar mean, on an uptick,
  while the 60-bar mean is above the 120-bar mean (uptrend filter).
  $105 lots, max 9, cooldown 1 bar. Means use the bars available so far
  (partial history early in the window) so trading can start at bar 13
  instead of waiting 120 bars for a full slow mean.
- Per-lot exits: take-profit TP_BASE + TP_STEP * lot_number bps
  (later lots ride further), stop-loss -SL bps, or a time exit.
- Trend-reversal exit (the confirmed lesson): close ALL lots the moment
  the 60-bar mean drops below the 120-bar mean -- a single uncaught
  downtrend wipes out the top-50 chance, so exit on the cross, do not
  wait for confirmation.
- Disaster brake: a strong, confirmed downtrend (60-bar mean >= 20 bps
  below the 120-bar mean, close below the 60-bar mean, running 10 bars)
  also sells everything. Backstop for any lot the reversal exit missed.
- Drought fallbacks: if no fill yet, the entry relaxes at bars 60 / 120 /
  180 so the bot still reaches the 20-trade bar in a flat or rising
  market where dips are rare.

Deterministic: integer arithmetic only, no clock, no randomness, no
network, no files. The batch handler is wrapped in try/except so one
bad bar cannot kill the run.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- sizing ---
LOT_NOTIONAL = 105_000_000  # $105 in micro-USDC (min buy is $100)
MAX_LOTS = 9
MAX_SLIPPAGE_BPS = 100

# --- entry ---
DIP_BPS = 3          # close >= 3 bps below the 13-bar mean
ENTRY_TREND_GAP_BPS = 0  # entry: 60-bar mean must sit this far above the 120-bar mean
UPTICK_BARS = 1      # consecutive up closes required (bounce confirmation)
MEAN_FAST = 13
MEAN_MID = 60
MEAN_SLOW = 120
COOLDOWN_BARS = 1    # bars between buys

# --- per-lot exits ---
# Tuned for a 240-bar window (see BUILD-REPORT.md): a FLAT take-profit
# (step 0) so every lot has the same reachable target and sells stack up
# toward the 20-trade minimum; a tight 80 bps stop; a 45-bar time exit so
# a stale lot does not sit for half the race.
TP_BASE_BPS = 30     # take-profit for every lot (flat)
TP_STEP_BPS = 0      # flat ladder: every lot targets the same 30 bps
SL_BPS = 80          # stop-loss
TIME_EXIT_BARS = 45  # time exit

# --- trend-reversal exit + disaster brake ---
REVERSAL_EXIT = True  # close all lots when the 60-bar mean drops below the 120-bar mean
REVERSAL_CONFIRM_BARS = 1  # bars the cross must persist (1 = fire on the cross)
REVERSAL_GAP_BPS = 0       # extra gap (bps) the mid mean must sit below the slow mean
BRAKE_GAP_BPS = 20   # disaster brake: 60-bar mean >= 20 bps below 120-bar mean
BRAKE_BARS = 10      # disaster brake: running 10 bars

# --- drought fallbacks (bar index in the window, if no fill yet) ---
# Scaled to a 240-bar window (24h v2 used 360/720/1080 on 1440 bars).
FALLBACK_1_BAR = 40   # DIP 3 -> 1
FALLBACK_2_BAR = 80   # DIP 1 -> 0, drop the uptick requirement
FALLBACK_3_BAR = 120  # drop the trend filter too


class Lot:
    """One bought lot: its quantity, fill price, and the bar it filled on."""

    __slots__ = ("qty", "fill_price", "fill_bar", "number")

    def __init__(self, qty, fill_price, fill_bar, number):
        self.qty = qty
        self.fill_price = fill_price
        self.fill_bar = fill_bar
        self.number = number

    def pnl_bps(self, close):
        """Unrealised move of this lot in bps vs its fill price (integer)."""
        return (close - self.fill_price) * 10000 // self.fill_price

    def take_profit_bps(self):
        return TP_BASE_BPS + TP_STEP_BPS * self.number


class Bot:
    """Per-run state: closes, lots, cooldown, and the reversal/brake trackers."""

    def __init__(self):
        self.closes = []          # closes, oldest first (ints, price_scale 5)
        self.lots = []            # open lots, FIFO (Lot)
        self.lot_counter = 0      # ever-increasing lot number (for the TP ladder)
        self.last_buy_bar = -10 ** 9
        self.total_buys = 0       # filled buys (for the drought fallbacks)
        self.brake_run = 0        # consecutive bars the brake condition holds
        self.reversal_run = 0     # consecutive bars the reversal condition holds
        self.prev_mid_above_slow = None  # trend state for the reversal cross

    def bar_index(self):
        return len(self.closes) - 1

    def mean(self, window):
        """Trailing mean over at most `window` closes (partial history early)."""
        n = len(self.closes)
        if n == 0:
            return None
        k = window if window < n else n
        return sum(self.closes[n - k:]) // k

    def dip_bps(self):
        """How far the latest close sits below the fast mean, in bps (<=0 if above)."""
        fast = self.mean(MEAN_FAST)
        close = self.closes[-1]
        return (fast - close) * 10000 // fast

    def uptick(self):
        """True when the last UPTICK_BARS closes are each above the one
        before (a bounce confirmation: 1 = a single up bar, 2+ = the
        bounce has held for more than one bar)."""
        n = UPTICK_BARS
        if len(self.closes) < n + 1:
            return False
        for k in range(1, n + 1):
            if self.closes[-k] <= self.closes[-k - 1]:
                return False
        return True

    def uptrend(self):
        """True when the mid mean sits above the slow mean by more than the
        entry gap (partial history ok). Strictly greater: when the means
        are computed on the same few bars they are equal, and equal means
        no trend information, not an uptrend. A gap > 0 keeps the bot from
        buying weak bounces inside a grind-down."""
        mid = self.mean(MEAN_MID)
        slow = self.mean(MEAN_SLOW)
        if mid is None or slow is None:
            return False
        return (mid - slow) * 10000 // slow > ENTRY_TREND_GAP_BPS

    def entry_params(self):
        """(dip_bps, need_uptick, need_uptrend) after the drought fallbacks."""
        bar = self.bar_index()
        if self.total_buys > 0:
            return (DIP_BPS, True, True)
        if bar >= FALLBACK_3_BAR:
            return (0, False, False)
        if bar >= FALLBACK_2_BAR:
            return (0, False, True)
        if bar >= FALLBACK_1_BAR:
            return (1, True, True)
        return (DIP_BPS, True, True)

    def may_buy(self, state):
        """Entry check: dip + uptick + uptrend, with cooldown, cash and lot room."""
        if len(self.closes) < MEAN_FAST:
            return False
        if self.bar_index() - self.last_buy_bar < COOLDOWN_BARS:
            return False
        if len(self.lots) >= MAX_LOTS:
            return False
        if state.cash < LOT_NOTIONAL:
            return False
        dip_needed, need_uptick, need_uptrend = self.entry_params()
        if self.dip_bps() < dip_needed:
            return False
        if need_uptick and not self.uptick():
            return False
        if need_uptrend and not self.uptrend():
            return False
        return True

    # --- exits ---

    def reversal_exit(self):
        """True when the mid mean has sat below the slow mean (by the gap,
        for the confirmation bars) and we hold lots.

        The confirmed lesson: close everything when the trend turns down.
        The confirmation bars / gap keep a one-bar whipsaw cross in chop
        from dumping lots at a small loss; a sustained reversal still exits.
        """
        if not REVERSAL_EXIT:
            return False
        if not self.lots:
            self.reversal_run = 0
            return False
        mid = self.mean(MEAN_MID)
        slow = self.mean(MEAN_SLOW)
        if mid is None or slow is None:
            self.reversal_run = 0
            return False
        gap_bps = (slow - mid) * 10000 // slow
        if gap_bps >= REVERSAL_GAP_BPS:
            self.reversal_run += 1
        else:
            self.reversal_run = 0
        return self.reversal_run >= REVERSAL_CONFIRM_BARS

    def brake_active(self):
        """Strong, confirmed downtrend: mid >= 20 bps below slow, close
        below mid, running 10 bars. Backstop for the reversal exit."""
        mid = self.mean(MEAN_MID)
        slow = self.mean(MEAN_SLOW)
        if mid is None or slow is None:
            return False
        gap_bps = (slow - mid) * 10000 // slow
        if gap_bps >= BRAKE_GAP_BPS and self.closes[-1] < mid:
            self.brake_run += 1
        else:
            self.brake_run = 0
        return self.brake_run >= BRAKE_BARS

    def lot_exit(self, lot):
        """Why this lot should exit now, or None: take-profit, stop-loss,
        or the time exit."""
        close = self.closes[-1]
        move = lot.pnl_bps(close)
        if move >= lot.take_profit_bps():
            return "tp"
        if move <= -SL_BPS:
            return "sl"
        if self.bar_index() - lot.fill_bar >= TIME_EXIT_BARS:
            return "time"
        return None

    # --- fills ---

    def apply_fills(self, batch):
        """Fold this batch's fills into the lots (buys open, sells close)."""
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            cid = fill.get("client_id", "")
            if cid.startswith("_"):
                continue
            side = fill.get("side")
            qty = int(fill.get("qty", "0"))
            if qty <= 0:
                continue
            if side == "buy":
                # Lot number = lots held when this one fills (0..8).
                # (An ever-increasing counter would give later lots absurd
                # TPs that never hit; with the flat 30 bps take-profit the
                # number only orders the lots.)
                # The fill bar is THIS bar's index: the fill arrives in
                # this batch, so bar_index() is the fill bar. (The wire
                # fill_bar is a millisecond timestamp, not a bar index --
                # using it would make bars_held hugely negative and the
                # time exit would never fire.)
                self.lots.append(
                    Lot(qty, int(fill["price"]), self.bar_index(), len(self.lots))
                )
                self.lot_counter += 1
                self.total_buys += 1
            elif side == "sell":
                # FIFO: close the oldest lot with this qty, else the oldest.
                idx = None
                for i, lot in enumerate(self.lots):
                    if lot.qty == qty:
                        idx = i
                        break
                if idx is None and self.lots:
                    idx = 0
                if idx is not None:
                    self.lots.pop(idx)

    def total_lot_qty(self):
        return sum(lot.qty for lot in self.lots)


def on_batch(state, batch):
    """Decide this bar's orders. Wrapped so one bad bar cannot kill the run."""
    try:
        return _on_batch(state, batch)
    except Exception:
        return []


def _on_batch(state, batch):
    bot = _BOT
    bars = batch.get("bars", [])
    bar = None
    for b in bars:
        if b.get("symbol") == SYMBOL:
            bar = b
            break
    if bar is None:
        return []
    bot.closes.append(int(bar["c"]))
    bot.apply_fills(batch)
    if state.warming_up:
        return []

    orders = []
    close = bot.closes[-1]

    # Exits first: a reversal or brake sells everything in one order.
    if bot.reversal_exit() or bot.brake_active():
        qty = bot.total_lot_qty()
        if qty > 0:
            orders.append({"side": "sell", "symbol": SYMBOL, "qty": qty, "max_slippage_bps": MAX_SLIPPAGE_BPS})
            bot.lots = []
        return orders

    # Per-lot exits (take-profit / stop-loss / time).
    exiting = []
    for lot in list(bot.lots):
        if bot.lot_exit(lot) is not None:
            exiting.append(lot)
    for lot in exiting:
        orders.append({"side": "sell", "symbol": SYMBOL, "qty": lot.qty, "max_slippage_bps": MAX_SLIPPAGE_BPS})
        bot.lots.remove(lot)

    # Entry: one $105 lot per bar at most.
    if bot.may_buy(state):
        orders.append(
            {"side": "buy", "symbol": SYMBOL, "notional_quote_units": LOT_NOTIONAL, "max_slippage_bps": MAX_SLIPPAGE_BPS}
        )
        bot.last_buy_bar = bot.bar_index()

    return orders


_BOT = Bot()


def main():
    makefun_bars.run(on_batch)


if __name__ == "__main__":
    main()
