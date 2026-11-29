"""BTC scalp bot for make.fun btc-race-4h-20261129-1500.

Strategy ("Tide", my own design, tuned on the 24h dev window):
the 1-minute bars of cbBTC/USDC barely move (std ~5.7 bps, ~30% of bars
flat) while a full-size round trip costs ~26-44 bps in fees, slippage and
pool impact, so most active trading loses money. Two things do work on the
dev window, and the bot does only those:

1. Dip tranches. After a sharp one-minute drop (close down 13 bps or more
   on the bar that just closed) the price reverts on average ~+24 bps over
   the next hour, so the bot buys a 200 USDC tranche and sells it at +100 bps
   over its fill price, at -30 bps, or after 90 bars, whichever comes first.
   (The reversion after a sharp drop has a fat right tail — a few dips
   recover far more than the average — so the wider take-profit captures
   more of it than +60 did in the first local grade.)
2. Pullback grid. The bot tracks the trailing 30-bar high and buys a
   100 USDC tranche when the close falls GRID_STEP bps below it, up to
   5 open grid tranches and at most one grid buy every 10 bars. Each
   tranche is sold at a take-profit over its own fill price that decays
   with age (10 bps, then 6 after 30 bars, then 3 after 60), so an old
   tranche banks a small win instead of waiting for a move that may not
   come; after 60 bars a tranche is sold only if its return is no worse
   than -20 bps, so a deep loser waits for a recovery instead of locking
   in the loss. The short hold is what keeps slots turning over: it is
   what lifts the quietest 4-hour block from 0 trades to ~19 on the dev
   window. Decoupling the grid from the last fill price (instead of
   buying 15 bps below the previous trade) is what makes the bot trade
   often enough: the race window needs at least 20 filled trades.

The position is capped at 900 USDC of the 1,000 USDC start, every order is
at least 100 USDC, and at most one order is sent per batch. A minute with
no CBBTC bar carries no new price, so the bot settles fills and waits
rather than re-trading the previous close; the dip rule likewise only
fires on two consecutive bars, never on a return spanning a gap. All
decisions are integer basis-point math on the closes the harness sends;
no wall clock, no environment, no randomness, so two runs on the same data
produce byte-identical action logs.

Protocol: agent-fun/bars-replay/v1 via the vendored SDK shim.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# --- strategy parameters (tuned on the 24h dev window) ---
GRID_STEP_BPS = 8         # grid buy: close this far below the trailing 30-bar high
GRID_HIGH_BARS = 30       # trailing window for the grid reference high
GRID_TP_BPS = 10          # grid tranche take-profit while young (< 30 bars)
GRID_TP_MID_BPS = 6       # grid tranche take-profit at 30-59 bars held
GRID_TP_OLD_BPS = 3       # grid tranche take-profit at 60+ bars held
GRID_TP_MID_AGE = 30      # age (bars) at which the grid take-profit steps down
GRID_TP_OLD_AGE = 60      # age (bars) at which the grid take-profit steps down again
GRID_HOLD_BARS = 60       # grid tranche max hold, in batches
GRID_HOLD_MIN_BPS = -20   # at max hold, sell only if the tranche is no worse than this
GRID_COOLDOWN_BARS = 10   # minimum bars between grid buys
GRID_MAX_TRANCHES = 5     # maximum open grid tranches at once
DIP_BPS = -13             # dip buy: 1-minute close-to-close return at/below this
DIP_TP_BPS = 100          # dip tranche take-profit, over its fill price
DIP_SL_BPS = 30           # dip tranche stop-loss, under its fill price
DIP_HOLD_BARS = 90        # dip tranche max hold, in batches
DIP_SIZE_USDC = 200       # dip tranche size
GRID_SIZE_USDC = 100      # grid tranche size
MAX_POS_USDC = 900        # cap on the position's value at the latest close
MAX_SLIPPAGE_BPS = 200    # per-order cap vs the latest close (1-min moves peak ~102 bps)


class TideBot:
    """One bot instance; all state is rebuilt from the harness messages."""

    def __init__(self):
        self.closes = []        # (seq, raw close) of CBBTC, in batch order
        self.tranches = []      # {"price": raw fill, "seq": decision seq, "kind": str, "size": quote units}
        self.pending = {}       # client_id -> {"kind": str, "size": quote units, "seq": int}
        self.last_grid_seq = -10 ** 9  # seq of the last grid buy (cooldown)
        self.next_id = 1
        self.price_scale = 5
        self.qty_scale = 8
        self.quote_scale = 6
        self.min_notional = 100_000_000
        self.dip_size = 200_000_000
        self.grid_size = 100_000_000
        self.max_pos = 900_000_000

    # -- setup ---------------------------------------------------------
    def on_hello(self, state):
        sym = state.symbols[SYMBOL]
        self.price_scale = sym["price_scale"]
        self.qty_scale = sym["qty_scale"]
        self.quote_scale = state.hello["capital"]["quote_scale"]
        self.min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        self.dip_size = max(DIP_SIZE_USDC * 10 ** self.quote_scale, self.min_notional)
        self.grid_size = max(GRID_SIZE_USDC * 10 ** self.quote_scale, self.min_notional)
        self.max_pos = MAX_POS_USDC * 10 ** self.quote_scale

    # -- helpers -------------------------------------------------------
    def _bps(self, now, ref):
        """(now - ref) in basis points, integer math, truncating toward zero."""
        if ref <= 0:
            return 0
        d = (now - ref) * 10_000
        return d // ref if d >= 0 else -((-d) // ref)

    def _sell_qty(self, state, close, target_quote):
        """Base qty (raw) worth ~target_quote at `close`, rounded up so the
        sell is worth at least the target at the latest close."""
        if close <= 0 or target_quote <= 0:
            return 0
        num = target_quote * 10 ** (self.qty_scale + self.price_scale)
        den = close * 10 ** self.quote_scale
        return -(-num // den)

    def _new_id(self):
        cid = "b%d" % self.next_id
        self.next_id += 1
        return cid

    # -- per-batch -----------------------------------------------------
    def on_batch(self, state, batch):
        # 1) Settle the orders decided on the previous batch from this
        #    batch's fills; drop anything still pending after one batch.
        for fill in batch.get("fills", []):
            cid = fill.get("client_id")
            entry = self.pending.pop(cid, None)
            if entry is None or str(cid).startswith("_"):
                continue
            if fill.get("status") == "filled":
                self.tranches.append({
                    "price": int(fill["price"]),
                    "seq": entry["seq"],
                    "kind": entry["kind"],
                    "size": entry["size"],
                })
        stale = [cid for cid, e in self.pending.items() if e["seq"] < state.seq - 1]
        for cid in stale:
            del self.pending[cid]

        # 2) Record this batch's own CBBTC bar. A minute with no bar
        #    carries no new price: state.close() would return the previous
        #    bar's close, and deciding on it would re-fire the same dip /
        #    grid signal on zero new information (a second dip buy for the
        #    same drop). Fills are settled above; with no bar, wait for
        #    the next real one.
        close = None
        for bar in batch.get("bars", []):
            if bar.get("symbol") == SYMBOL:
                close = int(bar["c"])
                break
        if close is None:
            return []
        self.closes.append((state.seq, close))

        # 3) Never trade during warm-up: orders would only be rejected.
        if state.warming_up:
            return []

        pos = state.positions.get(SYMBOL)
        pos_qty = pos.qty if pos is not None else 0
        pos_value = state.value(SYMBOL, pos_qty, close) if pos_qty else 0

        # 4) Exits first, oldest tranche first: take-profit, stop-loss or
        #    max hold, measured from the tranche's own fill price. A grid
        #    tranche's take-profit decays with age (10 -> 6 -> 3 bps), and
        #    at max hold it is sold only if it is no worse than -20 bps,
        #    so a deep loser waits for a recovery instead of locking in
        #    the loss.
        for tr in list(self.tranches):
            ret = self._bps(close, tr["price"])
            age = state.seq - tr["seq"]
            if tr["kind"] == "dip":
                done = ret >= DIP_TP_BPS or ret <= -DIP_SL_BPS or age >= DIP_HOLD_BARS
            else:
                if age < GRID_TP_MID_AGE:
                    tp = GRID_TP_BPS
                elif age < GRID_TP_OLD_AGE:
                    tp = GRID_TP_MID_BPS
                else:
                    tp = GRID_TP_OLD_BPS
                done = ret >= tp or (age >= GRID_HOLD_BARS and ret >= GRID_HOLD_MIN_BPS)
            if not done:
                continue
            self.tranches.remove(tr)
            if pos_qty <= 0:
                continue  # stale tranche: the pooled position is already gone
            if pos_value <= tr["size"]:
                qty = pos_qty  # empty the position: exempt from the min notional
                self.tranches.clear()  # the sale empties the pooled position
            else:
                qty = self._sell_qty(state, close, tr["size"])
                if qty > pos_qty:
                    qty = pos_qty
            return [{"side": "sell", "client_id": self._new_id(), "symbol": SYMBOL,
                     "qty": str(qty), "max_slippage_bps": MAX_SLIPPAGE_BPS}]

        # 5) Dip buy: a sharp one-minute drop, the strongest signal found.
        #    Only from two consecutive bars: a return spanning a missing
        #    bar is a multi-minute move, not the one-minute drop this rule
        #    is tuned on.
        ret_1m = 0
        if len(self.closes) >= 2 and self.closes[-1][0] == self.closes[-2][0] + 1:
            ret_1m = self._bps(self.closes[-1][1], self.closes[-2][1])
        if ret_1m <= DIP_BPS:
            if pos_value + self.dip_size <= self.max_pos and state.cash >= self.dip_size:
                cid = self._new_id()
                self.pending[cid] = {"kind": "dip", "size": self.dip_size, "seq": state.seq}
                return [{"side": "buy", "client_id": cid, "symbol": SYMBOL,
                         "notional_quote_units": str(self.dip_size),
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]

        # 6) Grid buy: the close fell a step below the trailing 30-bar
        #    high. Capped at 5 open grid tranches and one grid buy every
        #    10 bars, so a falling market cannot stack tranches faster
        #    than they can be worked off.
        grid_open = sum(1 for tr in self.tranches if tr["kind"] == "grid")
        high = max(c for _, c in self.closes[-GRID_HIGH_BARS:])
        if (grid_open < GRID_MAX_TRANCHES
                and state.seq - self.last_grid_seq >= GRID_COOLDOWN_BARS
                and close * 10_000 < high * (10_000 - GRID_STEP_BPS)):
            if pos_value + self.grid_size <= self.max_pos and state.cash >= self.grid_size:
                cid = self._new_id()
                self.pending[cid] = {"kind": "grid", "size": self.grid_size, "seq": state.seq}
                self.last_grid_seq = state.seq
                return [{"side": "buy", "client_id": cid, "symbol": SYMBOL,
                         "notional_quote_units": str(self.grid_size),
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]

        return []


def main():
    bot = TideBot()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)


if __name__ == "__main__":
    main()
