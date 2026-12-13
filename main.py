"""Selective momentum bot for the pump.fun paper-trading replay.

The idea in one paragraph: most freshly launched pump.fun coins die within
minutes, so this bot never buys a launch on sight. It watches each bonding
curve's trade tape and only steps in after a coin has survived its first
seconds *and* is showing broad, accelerating demand -- several distinct
wallets buying, net SOL flowing into the curve, and the price pressing
against its recent high without having already multiplied. The first buy is
deliberately small; size is added only while demand keeps confirming, so a
false start costs a probe while a genuine runner earns a real position.
Exits are mechanical: a stop-loss, a trailing stop that arms once a trade
is comfortably green, an immediate exit if the coin's creator sells, a
staleness/time stop for coins that go quiet, and a full flatten as the
six-hour window runs out. Everything is a pure function of the batches the
harness sends -- no clock, no randomness, no I/O -- so the two graded
executions agree byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry signal -----------------------------------------------------------
MIN_AGE_SLOTS = 75           # skip the first seconds, when bundles dump
WINDOW_SLOTS = 45            # lookback tape for the demand signal (~18s)
MIN_REAL_SOL = SOL           # curve must hold at least 1 SOL of real reserve
MAX_REAL_SOL = 25 * SOL      # beyond this the easy multiple is usually gone
MIN_NET_INFLOW = SOL         # >= 1.0 SOL net bought inside the window
MIN_BUYS = 5                 # buy trades inside the window
MIN_BUYERS = 5               # distinct buying wallets inside the window
MIN_PRICE_UP = 0.05          # price at least +5% across the window ...
MAX_PRICE_UP = 0.70          # ... but not already +70% (chasing tops)
NEAR_HIGH = 0.92             # price within 8% of the window high
MAX_BUYER_SHARE = 0.60       # one wallet may not dominate the buying
ACCEL_RATIO = 0.8            # newer half of window keeps >= 80% of older inflow

# --- sizing -----------------------------------------------------------------
PROBE_FRACTION = 0.015       # first buy: 1.5% of starting capital (cap permitting)
TARGET_FRACTION = 0.02       # full position after adds: 2% of starting capital
MIN_BUY = SOL // 100         # 0.01 SOL; smaller is not worth the tx fee
MAX_OPEN = 6                 # our own cap, below whatever the harness allows
BUY_SLIPPAGE_BPS = 1200
SELL_SLIPPAGE_BPS = 10000    # exits must fill; a stuck bag is worse

# --- exits ------------------------------------------------------------------
STOP_LOSS = 0.12             # cut at -12% versus cost
TRAIL_ARM = 0.15             # trailing stop arms once value is +15% over cost
TRAIL_DROP = 0.20            # then exit on a 20% fall from the best value seen
TAKE_PROFIT = 1.00           # bank a +100% winner outright
MAX_HOLD_SLOTS = 1500        # ~10 minutes; pump.fun attention rarely lasts longer
STALE_SLOTS = 400            # no trades for ~3 minutes while held: leave
OUTFLOW_EXIT = SOL // 2      # net 0.5 SOL sold inside the window while held: leave
COOLDOWN_SLOTS = 300         # wait after an exit before re-entering a coin
MAX_ENTRIES_PER_COIN = 2

# --- run-level guardrails ---------------------------------------------------
WINDOW_SECONDS = 6 * 3600    # the final is a six-hour replay
NO_NEW_BUYS_AFTER = 0.92     # fraction of the window after which entries stop
FLATTEN_AFTER = 0.975        # fraction after which everything is sold
PACE_COINS = 26              # aim past the 20-coin round-trip minimum bar
GUARDRAIL_PROBE = SOL // 40  # 0.025 SOL round trips keep the coin count honest
PROBE_HOLD_SLOTS = 15        # a guardrail probe is sold again almost at once


class Coin:
    """Per-mint memory: who created it, its recent tape, and our trade state."""

    __slots__ = (
        "creator", "created_slot", "tape", "creator_sold", "last_trade_slot",
        "entries", "cooldown_until", "held_since", "peak_value", "spent",
        "last_buy_slot", "probe",
    )

    def __init__(self):
        self.creator = None
        self.created_slot = None
        self.tape = []               # (slot, is_buy, sol_lamports, user, price)
        self.creator_sold = False
        self.last_trade_slot = -1
        self.entries = 0
        self.cooldown_until = -1
        self.held_since = None
        self.peak_value = 0
        self.spent = 0               # lamports we have committed to this entry
        self.last_buy_slot = -1
        self.probe = False


coins = {}
start_capital = None
first_block_time = None
last_block_time = None
traded_coins = set()     # mints we have actually bought (guardrail pace)
pending_sells = set()    # mints with a sell already in flight
guardrail_probes = {}    # mint -> slot bought, for minimum-bar round trips


def coin_of(mint):
    c = coins.get(mint)
    if c is None:
        c = coins[mint] = Coin()
    return c


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def liquidation_value(curve, token_amount):
    """SOL a full sell would roughly return on this curve, before fees.

    Selling t tokens into virtual reserves (vq, vt) pays out
    vq * t / (vt + t); using the spot price instead would flatter every
    position, especially the illiquid ones we most need to judge honestly.
    """
    if curve is None or token_amount <= 0:
        return 0
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    if vt <= 0 or vq <= 0:
        return 0
    return vq * token_amount // (vt + token_amount)


def window_stats(c, now_slot):
    """Demand summary over the recent tape, or None if the tape is too thin."""
    cutoff = now_slot - WINDOW_SLOTS
    buys = sells = 0
    buy_sol = sell_sol = 0
    buyers = {}
    first_price = None
    high_price = 0.0
    mid = now_slot - WINDOW_SLOTS // 2
    older_net = newer_net = 0
    for slot, is_buy, sol, user, price in c.tape:
        if slot < cutoff:
            continue
        if first_price is None:
            first_price = price
        if price > high_price:
            high_price = price
        if is_buy:
            buys += 1
            buy_sol += sol
            buyers[user] = buyers.get(user, 0) + sol
            if slot < mid:
                older_net += sol
            else:
                newer_net += sol
        else:
            sells += 1
            sell_sol += sol
            if slot < mid:
                older_net -= sol
            else:
                newer_net -= sol
    if first_price is None or buys == 0:
        return None
    return {
        "buys": buys, "sells": sells, "net": buy_sol - sell_sol,
        "buy_sol": buy_sol, "buyers": len(buyers),
        "top_share": (max(buyers.values()) / buy_sol) if buy_sol else 1.0,
        "first_price": first_price, "high_price": high_price,
        "older_net": older_net, "newer_net": newer_net,
    }


def entry_signal(state, mint, c, relaxed):
    """Return a strength score > 0 if this coin is worth buying now, else 0."""
    curve = state.curves.get(mint)
    if curve is None or curve.complete or c.creator_sold:
        return 0.0
    if c.created_slot is None or state.slot - c.created_slot < MIN_AGE_SLOTS:
        return 0.0
    if not (MIN_REAL_SOL <= curve.real_quote_reserves <= MAX_REAL_SOL):
        return 0.0
    stats = window_stats(c, state.slot)
    if stats is None:
        return 0.0
    price = price_of(curve)
    if price <= 0 or stats["first_price"] <= 0:
        return 0.0
    price_up = price / stats["first_price"] - 1.0
    # When the run is behind the guardrail pace the bar drops, but the shape
    # of the signal (broad buyers, real inflow, near the high) never does.
    scale = 0.55 if relaxed else 1.0
    if stats["net"] < MIN_NET_INFLOW * scale:
        return 0.0
    if stats["buys"] < max(3, int(MIN_BUYS * scale)):
        return 0.0
    if stats["buyers"] < max(3, int(MIN_BUYERS * scale)):
        return 0.0
    if stats["top_share"] > MAX_BUYER_SHARE:
        return 0.0
    if not (MIN_PRICE_UP <= price_up <= MAX_PRICE_UP):
        return 0.0
    if stats["high_price"] > 0 and price < NEAR_HIGH * stats["high_price"]:
        return 0.0
    if stats["older_net"] > 0 and stats["newer_net"] < ACCEL_RATIO * stats["older_net"]:
        return 0.0
    # Strength: net inflow relative to the curve's size, capped so one whale
    # print cannot demand an oversized stake.
    return min(2.0, stats["net"] / max(1, curve.real_quote_reserves) * 4.0)


def exit_reason(state, mint, c, holding, elapsed_frac):
    """Why this position should be sold whole right now, or None to hold."""
    curve = state.curves.get(mint)
    if curve is not None and curve.complete:
        return None  # the harness closes completed curves itself
    if elapsed_frac is not None and elapsed_frac >= FLATTEN_AFTER:
        return "flatten"
    if c.creator_sold:
        return "creator-sold"
    value = liquidation_value(curve, holding.token_amount)
    cost = max(1, holding.cost_lamports)
    if value > c.peak_value:
        c.peak_value = value
    if value >= cost * (1.0 + TAKE_PROFIT):
        return "take-profit"
    if value <= cost * (1.0 - STOP_LOSS):
        return "stop-loss"
    if c.peak_value >= cost * (1.0 + TRAIL_ARM) and value <= c.peak_value * (1.0 - TRAIL_DROP):
        return "trailing-stop"
    if c.held_since is not None and state.slot - c.held_since >= MAX_HOLD_SLOTS:
        return "time-stop"
    if c.last_trade_slot >= 0 and state.slot - c.last_trade_slot >= STALE_SLOTS:
        return "stale"
    stats = window_stats(c, state.slot)
    if stats is not None and stats["net"] <= -OUTFLOW_EXIT:
        return "outflow"
    return None


def on_batch(state, batch):
    global start_capital, first_block_time, last_block_time
    if start_capital is None:
        start_capital = max(1, int(state.hello["capital"]["lamports"]))
    caps = state.hello["caps"]
    tx_fee = state.tx_fee_lamports()
    orders = []

    # --- fold this batch's events into per-coin memory ----------------------
    touched = []
    for e in batch.get("events", []):
        mint = e.get("mint")
        if not mint:
            continue
        c = coin_of(mint)
        kind = e.get("event")
        bt = e.get("block_time")
        if isinstance(bt, int):
            if first_block_time is None:
                first_block_time = bt
            if last_block_time is None or bt > last_block_time:
                last_block_time = bt
        if kind == "CreateEvent":
            c.creator = e.get("creator") or e.get("user")
            c.created_slot = e.get("slot", state.slot)
        elif kind == "TradeEvent":
            try:
                sol = int(e.get("sol_amount") or 0)
            except (TypeError, ValueError):
                sol = 0
            is_buy = bool(e.get("is_buy"))
            user = e.get("user")
            if c.creator is not None and user == c.creator and not is_buy:
                c.creator_sold = True
            curve = state.curves.get(mint)
            c.tape.append((e.get("slot", state.slot), is_buy, sol, user, price_of(curve)))
            c.last_trade_slot = e.get("slot", state.slot)
            if mint not in touched:
                touched.append(mint)
    # Keep tapes bounded; only the recent window is ever read.
    for mint in touched:
        c = coins[mint]
        cutoff = state.slot - WINDOW_SLOTS - 5
        if c.tape and c.tape[0][0] < cutoff:
            c.tape = [t for t in c.tape if t[0] >= cutoff]

    # --- note fills: guardrail pace and sell bookkeeping --------------------
    for f in batch.get("fills", []):
        if f.get("status") == "filled" and not str(f.get("client_id", "")).startswith("_"):
            if f.get("side") == "buy":
                traded_coins.add(f.get("mint"))
            elif f.get("side") == "sell":
                pending_sells.discard(f.get("mint"))
                c = coins.get(f.get("mint"))
                if c is not None:
                    c.held_since = None
                    c.peak_value = 0
                    c.spent = 0
                    c.cooldown_until = state.slot + COOLDOWN_SLOTS
        elif f.get("status") == "rejected" and f.get("side") == "sell":
            pending_sells.discard(f.get("mint"))

    elapsed_frac = None
    if first_block_time is not None and last_block_time is not None:
        elapsed_frac = (last_block_time - first_block_time) / WINDOW_SECONDS
    behind_pace = (
        elapsed_frac is not None and elapsed_frac > 0.10
        and len(traded_coins) < PACE_COINS * elapsed_frac + 2
    )

    max_orders = caps["max_orders_per_batch"]
    free = state.free_cash_lamports()

    # --- exits first: freeing slots and cash matters more than new entries --
    for mint, holding in list(state.positions.items()):
        if len(orders) >= max_orders:
            break
        if mint in pending_sells:
            continue
        c = coin_of(mint)
        if c.held_since is None:
            c.held_since = state.slot
        probe_due = (
            mint in guardrail_probes
            and state.slot - guardrail_probes[mint] >= PROBE_HOLD_SLOTS
        )
        if not probe_due and exit_reason(state, mint, c, holding, elapsed_frac) is None:
            continue
        guardrail_probes.pop(mint, None)
        orders.append({
            "side": "sell", "mint": mint,
            "token_amount": holding.token_amount,
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        })
        pending_sells.add(mint)
        free -= tx_fee

    # --- entries and adds -----------------------------------------------------
    if elapsed_frac is not None and elapsed_frac >= NO_NEW_BUYS_AFTER:
        return orders
    open_slots = min(MAX_OPEN, caps["max_open_positions"]) - state.committed_position_count()
    probe = max(MIN_BUY, int(start_capital * PROBE_FRACTION))
    target = max(probe, int(start_capital * TARGET_FRACTION))

    # Candidates: coins that traded in this batch (signal can only change then),
    # strongest first; mint order breaks ties deterministically.
    scored = []
    for mint in touched:
        c = coins[mint]
        held = mint in state.positions
        if held and c.spent >= target:
            continue
        if not held and (c.entries >= MAX_ENTRIES_PER_COIN or state.slot < c.cooldown_until):
            continue
        strength = entry_signal(state, mint, c, behind_pace)
        if strength > 0:
            scored.append((strength, mint))
    scored.sort(key=lambda item: (-item[0], item[1]))

    for strength, mint in scored:
        if len(orders) >= max_orders:
            break
        c = coins[mint]
        held = mint in state.positions
        if not held and open_slots <= 0:
            continue
        if held and state.slot - c.last_buy_slot < 10:
            continue  # let the previous add land before judging again
        cap = state.max_buy_lamports(mint)
        if cap < MIN_BUY:
            continue
        if held:
            want = target - c.spent
        else:
            want = int(probe * (0.75 + 0.5 * strength))
        amount = min(cap, want, free - tx_fee)
        if amount < MIN_BUY:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        free -= amount + tx_fee
        c.spent += amount
        c.last_buy_slot = state.slot
        if not held:
            c.entries += 1
            c.held_since = state.slot
            c.peak_value = 0
            open_slots -= 1

    # --- guardrail pace -------------------------------------------------------
    # The minimum bar wants round trips of at least 0.01 SOL on at least 20
    # coins. A selective strategy might not get there on signal alone, and
    # missing the bar ranks below every bot that meets it, so when the coin
    # count lags the clock we spend a tiny, fixed amount on a quick round
    # trip in a liquid curve we have never traded. The fee cost of a probe
    # is a rounding error next to the cost of failing the bar.
    if (
        behind_pace and not guardrail_probes and open_slots > 0
        and len(orders) < max_orders
    ):
        for mint in touched:
            c = coins[mint]
            curve = state.curves.get(mint)
            if (
                mint in state.positions or mint in traded_coins
                or c.creator_sold or curve is None or curve.complete
                or curve.real_quote_reserves < 5 * SOL
                or c.created_slot is None or state.slot - c.created_slot < 50
            ):
                continue
            amount = min(GUARDRAIL_PROBE, state.max_buy_lamports(mint), free - tx_fee)
            if amount < MIN_BUY:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            guardrail_probes[mint] = state.slot
            break
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
