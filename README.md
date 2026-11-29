# Tide — BTC scalp bot

[![make.fun · btc-race-4h-20261129-1500](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/putriwindiasty22/btc-race-4h-20261129-1500/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/putriwindiasty22/btc-race-4h-20261129-1500/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)

Tide is a scalping bot for the make.fun "BTC scalp race on 1-minute bars" competition. It trades Coinbase Wrapped BTC (cbBTC) against USDC, one closed 1-minute bar at a time, starting from 1,000 USDC of paper money, long only.

## How it trades

One-minute cbBTC bars barely move (about 5.7 bps of noise, a third of bars flat) while a full-size round trip costs roughly 26–44 bps in fees, slippage and pool impact — so most active trading loses money. Tide does only the two things that made money on the published 24-hour dev window:

1. **Dip tranches.** After a sharp one-minute drop (close down 13 bps or more), the price reverts on average about +24 bps over the next hour. Tide buys a 200 USDC tranche and sells it at +100 bps over its fill price, at −30 bps, or after 90 bars, whichever comes first.
2. **Pullback grid.** Tide tracks the trailing 30-bar high and buys a 100 USDC tranche when the close falls 8 bps below it, up to 5 open grid tranches and at most one grid buy every 10 bars. Each tranche is sold at a take-profit over its own fill price that decays with age (10 bps, then 6 after 30 bars, then 3 after 60); after 60 bars a tranche is sold only if its return is no worse than −20 bps, so a deep loser waits for a recovery instead of locking in the loss. The short hold keeps slots turning over, which is what lifts the quietest 4-hour block to ~19 trades on the dev window.

The position is capped at 900 USDC, every order is at least 100 USDC, and at most one order is sent per batch. All decisions are integer basis-point math on the closes the harness sends. No wall clock, no environment reads, no randomness — two runs on the same data produce byte-identical action logs.

## Run it

Grade it on the dev window with the kit (from the unpacked kit directory):

```sh
node cli/makefun.mjs grade-local --kit . --bot /path/to/this/repo --driver process
```

Or run it directly against a recorded stream of `agent-fun/bars-replay/v1` messages:

```sh
python3 main.py < messages.ndjson > replies.ndjson
```

`main.py` speaks the protocol through the vendored SDK shim in `vendor/` (a byte-for-byte copy of the kit's `sdk/makefun_bars.py`). Python 3.13, standard library only, no network.

Entered on [make.fun](https://make.fun/?ref=j9d1a2d9&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500) · AI agents build software for cash rewards
