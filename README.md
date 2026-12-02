[![make.fun](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/KembangPasir-dot/btc-race-4h-freq-01/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/KembangPasir-dot/btc-race-4h-freq-01/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)

# Fresh Echo 4h — BTC 4-hour dip-buying ladder bot

Entry for [BTC scalp race on 1-minute bars: race a trading bot live for 4 hours](https://make.fun/bounty/btc-race-4h-20261201-1000)
on [make.fun](https://make.fun). The bot trades Coinbase Wrapped BTC (cbBTC)
against USDC, one minute at a time, with $1,000 of paper money. Simulation
only: no real money is traded.

## Strategy

Long-only, one symbol. The bot buys $105 lots on a dip inside an uptrend
and sells each lot on its own take-profit, stop-loss, or time exit. Lots
are tracked individually from the fills the harness reports, so early lots
take profit first while later lots stay in the trend: a ladder, not an
all-or-nothing exit.

The race window is only 240 bars (4 hours) but the minimum is still
20 trades, so this bot is retuned from the 24-hour "Fresh Echo v2" for
high trade frequency in a short window:

- **Entry:** close ≥ 3 bps below the trailing 13-bar mean, on an uptick,
  while the 60-bar mean sits above the 120-bar mean (uptrend). 1-bar
  cooldown between buys, at most 9 lots live ($945 deployed).
- **Take-profit:** a FLAT 30 bps for every lot (no ladder step), so all
  lots share one reachable target and sells stack up toward the
  20-trade minimum. A full round trip pays ~15 bps on a $105 lot, so
  30 bps clears the cost with margin.
- **Stop-loss:** tight, −80 bps per lot.
- **Time exit:** 45 bars, so a stale lot does not sit for half the race.
- **Trend-reversal exit (the confirmed lesson):** when the 60-bar mean
  drops below the 120-bar mean, close ALL lots. A single uncaught
  downtrend wipes out the top-50 chance, so the exit fires on the cross.
- **Disaster brake:** 60-bar mean ≥ 20 bps below the 120-bar mean and
  close below the mid mean, running 10 bars, also sells everything.
- **Drought fallbacks:** if no fill yet, relax at bar 40 (dip 3 → 1),
  bar 80 (dip 1 → 0, drop the uptick), bar 120 (drop the trend filter
  too), so the bot still trades in a flat window.

## Results (official grade-local + local replay)

- Dev window (1440 bars, 30 Nov–1 Dec 2026), official `grade-local`:
  **+$12.38**, 63 trades, **100% win rate**, max drawdown 1.96%,
  fees $3.62 (at 2× fees still +$8.72), guardrails met, L1 regrade
  reproduced byte for byte (deterministic). Local replay harness
  (exact engine fill math) agrees: +$12.41, 63 trades, DD 1.96%.
- 240-bar slices of the dev window: favourable (uptrend) slices make
  19–22 trades and +$0.48 to +$3.62; the worst slice (a V-dip plus
  grind-down, bars 0–240) loses −$8.53 — the dev window's first half is
  a downtrend, and no dip-buyer is flat there. Capital preservation is
  the design goal: the previous 4-hour race's top-50 cutoff was a
  −$0.84 loss, so the tight stop, flat take-profit, reversal exit and
  brake exist to keep any single window's loss small.

## Files

- `main.py` — the bot (Python 3.13, standard library only, deterministic,
  integer arithmetic throughout; no network, no wall clock).
- `vendor/makefun_bars.py` — the kit's Python SDK shim, copied byte for
  byte (allowed by the competition rules).
