# Pump.fun Paper Sprint Bot

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/fsrx123/pump-paper-sprint-bot/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/fsrx123/pump-paper-sprint-bot/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

A selective momentum bot for the make.fun pump.fun paper-trading replay
(six hours of real chain data, ranked by net PnL in SOL). Entry by
[@fusu888](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c).

## Why selective

Most pump.fun launches die within minutes, and the first seconds are
dominated by bundled wallets that dump on whoever snipes blindly. Buying
everything is a slow bleed of fees and rugs. This bot instead waits for
evidence that strangers actually want a coin, risks a small probe first,
and only commits real size to coins that keep proving demand. Capital
preservation plus riding a few confirmed runners beats spraying the book.

## Entry rules

A coin becomes buyable only when **all** of these hold:

- It is at least ~75 slots old, so the first-seconds bundled dump is over
  but the move is still young.
- Its curve holds between 1 and 25 SOL of real reserve — liquid enough
  to exit, not so large that the move is already done.
- In the last ~45 slots: at least 1 SOL of net inflow, at least 5 buys
  from at least 5 distinct wallets, and no single wallet accounts for
  more than 60% of the buying.
- The price is up 5–70% across that window and still within 8% of the
  window high (rising, but not already vertical).
- Inflow is not fading: the newer half of the window keeps at least 80%
  of the older half's net inflow.
- The coin's creator has never sold. A creator sell bans the coin for
  entry and forces an exit if we already hold it.

If the run falls behind the pace needed for the 20-coin round-trip
minimum bar, the inflow/buyer thresholds relax somewhat — but the shape
of the signal (broad buyers, real inflow, near the high) never does.

## Sizing

- First buy is a probe of about 1.5% of starting capital, scaled modestly
  by signal strength, and always within the harness's per-reply size cap
  (a fraction of the curve's real reserve) — on young curves that cap,
  not the probe, is usually what binds.
- Adds follow only while the entry signal still holds, up to about 2% of
  starting capital per coin, with at most 6 positions open at once.
  Local replay tuning showed that pyramiding aggressively into strength
  mostly bought the top and paid extra curve fees, so adds stay small.
- If the distinct-coin count lags the clock, tiny 0.025 SOL guardrail
  round trips in liquid, never-traded curves keep the run comfortably
  past the 20-coin minimum bar; each probe is sold again almost at once.
- Free cash, pending orders and per-order tx fees are accounted for
  before every buy; nothing is sent that the account cannot cover.

## Exit rules

Positions are valued at honest liquidation value — what selling the whole
bag into the bonding curve would actually return — not spot price. The
whole position is sold on the first of:

- take-profit at +100% versus cost;
- stop-loss at −12% versus cost;
- trailing stop: once value has reached +15% over cost, a 20% fall from
  the best value seen exits;
- the creator sells, or net outflow over the recent window reaches
  0.5 SOL;
- the coin goes stale (no trades for ~400 slots) or the position has
  been held ~1500 slots;
- the six-hour window is nearly over (full flatten; no new buys in the
  last stretch).

After an exit a coin cools down for 300 slots and may be re-entered at
most twice in the run.

## Determinism and robustness

The bot is a pure function of the harness batches: no wall clock, no
randomness, no network, no file I/O. Missing or malformed event fields
are tolerated rather than crashing the run. It speaks the
`agent-fun/replay/v2` protocol through the vendored SDK in
`vendor/makefun_bot.py`; the strategy itself lives in `main.py`.

## Running the local grader

From the competition kit directory:

```sh
node cli/makefun.mjs grade-local --kit . --bot /path/to/pump-paper-sprint-bot --driver process
```

Add `--stress 5` to replay several windows. The grader executes the bot
twice and requires byte-identical action logs, so run it with
`PYTHONHASHSEED=0` if you drive `main.py` by hand.
