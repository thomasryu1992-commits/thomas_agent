"""Strategy ladder: turn a cell of the signal lab's map into a book, and ask whether it survives costs and time.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` (Thomas 2026-11-13). The map (``signal_lab``) says where a variable
ranks returns before costs. This module holds the logics that build a strategy from such a cell, and the two rungs
after the map: the book net of the engine's costs on the development years, and its stability when the years take
turns being left out.

- **L1, the rank-weight book.** Every ranked coin is held, long or short by which side of the middle rank it is on
  and in proportion to its distance from it, each side summing to one, no coin above :data:`NAME_CAP` of its side.
  The six-against-six basket staked a side on a handful of coins; a variable that is right about ranks and wrong
  about the few largest moves loses there.
- **L2, the scenario-switching book.** L1's weights, with the direction read from the scenario at the decision. The
  direction of each scenario is the sign of the variable's rank correlation in the *other* years: a year's positions
  never use that year's returns.
- **What a logic fixes is fixed here**, before a candidate is measured: the tier, the weights, the cap, the engine's
  costs and funding. A changed value is a new logic.
- **Chance.** L1 is read beside random variables built into the same book. L2 is read beside placebo scenarios: the
  same spells in a shuffled order, switched by the same rule.
- **Development years only.** Everything runs on :data:`SPAN` through the lab's cut market; nothing reads 2025.

``run`` is sandbox-only and prints one report for every registered candidate.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import functools
import io
import json
import math
import os
import random
import statistics
import sys
import zipfile
from array import array
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.mvp_runtime import timeutil  # noqa: E402
from runtime.mvp_runtime.cli_common import EXIT_BLOCKED, EXIT_OK, EXIT_USAGE  # noqa: E402
from scripts.research import basket_search as bs  # noqa: E402
from scripts.research import cross_section_basket as xsb  # noqa: E402
from scripts.research import signal_lab as lab  # noqa: E402

SPEC = "STRATEGY_DISCOVERY_LOOP_V0.1"
SPAN = lab.SPAN
NAME_CAP = 0.10                            # the most of one side a single coin may be
RANDOM_BOOKS = 10                          # of each kind of random variable, built into L1 for comparison
PLACEBO_SCENARIOS = 20                     # shuffled-spell scenario sequences L2 is read beside
STABILITY_SHARE = 0.5                      # of the entry return the year-by-year mean must reach
MAX_NEGATIVE_YEARS = 2

# The candidates of this round, fixed before any of them was measured (the proposal's ledger).
CANDIDATES: dict[str, dict[str, str]] = {
    "C001": {"round": "1", "logic": "L1", "variable": "idio_vol_30", "long": "low", "tier": "top30", "accounting": "engine",
             "from": "the map's one lead: low-volatility coins lead the next week"},
    "C002": {"round": "1", "logic": "L2", "variable": "funding_30", "axis": "heat", "tier": "top30", "accounting": "engine",
             "from": "the map's sign flip: high funding lags when funding is hot and leads when it is cool"},
    # Round 2, registered 2026-11-13 before either was measured: the same lead under the ladder's own accounting,
    # and under the risk-matched logic that C001's miss asked for.
    "C003": {"round": "2", "logic": "L1", "variable": "idio_vol_30", "long": "low", "tier": "top30", "accounting": "held",
             "from": "C001's lead again, with quantities held for the week instead of re-set daily"},
    "C004": {"round": "2", "logic": "L8", "variable": "idio_vol_30", "long": "low", "tier": "top30", "accounting": "held",
             "from": "C001 lost with the market rising: weights by risk, the leftover market exposure hedged in Bitcoin"},
}
HEDGE = bs.REFERENCE                       # the coin a risk-matched book's leftover market exposure is hedged in
# A position that would pay more than this a week in funding, at its last seven days' rate, is not held (L9). The
# lead's own size on the map is about 65 bps a week between the top and bottom thirds, so about half of that a side:
# a position paying it away has nothing left.
FUNDING_FLOOR = 0.0030
MIN_SIDE = 4                               # coins a side needs after the funding filter, or the book is flat
HOLD_ANCHOR = date(2020, 1, 5)             # a Sunday; multi-week holding counts decisions from here
CANDIDATES.update({
    # Round 3, registered 2026-11-13 before any was measured: the low-volatility lead through the two logics the
    # second round's deaths pointed at, and through both together.
    "C005": {"round": "3", "logic": "L9", "variable": "idio_vol_30", "long": "low", "tier": "top30", "accounting": "held",
             "from": "C004 paid about 5.7% a year in funding: the same book without the positions that pay it"},
    "C006": {"round": "3", "logic": "L8", "variable": "idio_vol_30", "long": "low", "tier": "top30", "accounting": "held4",
             "from": "the map's 28-day cells hold for this variable: the same book decided every fourth week"},
    "C007": {"round": "3", "logic": "L9", "variable": "idio_vol_30", "long": "low", "tier": "top30", "accounting": "held4",
             "from": "both changes together"},
    # Round 5, registered 2026-11-13 before any was measured: the map's new lead, and the tail-out universe for it
    # and for the low-volatility lead.
    "C008": {"round": "5", "logic": "L9", "variable": "taker_buy_share_30", "long": "high", "tier": "top30",
             "accounting": "held4", "from": "the fourth round's lead: coins bought aggressively go on to lead"},
    "C009": {"round": "5", "logic": "L9T", "variable": "taker_buy_share_30", "long": "high", "tier": "top30",
             "accounting": "held4", "from": "the same book without the tail of its universe"},
    "C010": {"round": "5", "logic": "L9T", "variable": "idio_vol_30", "long": "low", "tier": "top30",
             "accounting": "held4", "from": "C007, which lost 2026, without the tail of its universe"},
})

Direction = Callable[[date], int]          # +1 long the high end, -1 long the low end, 0 flat

# --- rung 4: the confirm span, on a budget (D4) -------------------------------------------------------------------
CONFIRM = bs.CONFIRM                       # 2025-01-01 .. 2026-09-30; the days after it stay reserved
CONFIRM_BUDGET = 5                         # reads in all; at most one a month
CONFIRM_ALPHA = 0.10                       # the k-th read is held to alpha / k
# The reads, in order. A candidate is written here BEFORE its read, with everything the read fixes, and is never
# removed. C002's directions are the ones every leave-one-year-out fold learned on the development years. A line whose
# candidate closed before its read carries ``released``: it stays as the record, opens nothing, and its number is free
# for a later line.
CONFIRM_READS: tuple[dict[str, Any], ...] = (
    {"read": 1, "candidate": "C002", "signs": {"cool": 1, "hot": -1}, "registered": "2026-11-13",
     "asked": "D5, Thomas 2026-11-13"},
    # C007 holds one direction, so there is nothing to freeze but the candidate itself (its logic, its accounting
    # and their fixed values are in CANDIDATES and the constants above).
    {"read": 2, "candidate": "C007", "registered": "2026-11-13", "asked": "D6, Thomas 2026-11-13"},
    # C010 is C007 without its universe's tail. C007's result on this span is known (0.08; 2025 +15.3%, 2026 -11.9%),
    # so this read is a diagnosis of the cause as much as a test of the book.
    {"read": 3, "candidate": "C010", "registered": "2026-11-13", "asked": "D8, Thomas 2026-11-13"},
    # L31 is not a ladder candidate: its own tool (``scripts/research/composite.py``) was to read it, not before
    # 2026-12-13. The overlap door closed L31 before that (section 124), so read 4 is unspent and unassigned.
    {"read": 4, "candidate": "L31", "registered": "2026-11-20", "asked": "section 119.5 Q1 and Q4, Thomas 2026-11-20",
     "released": "2026-11-22: L31 closed at the overlap door, no read (section 124; Thomas 2026-11-22)"},
)
# read number -> the run that spent it. Filled in the commit that records the result; ``confirm`` refuses a read
# that is already here.
CONFIRM_DONE: dict[int, str] = {
    1: "20261113T042318Z-1057691 at a7ccd64b: C002 CONFIRM_FAIL, annual Sharpe -0.942 against 1.0",
    2: "20261113T052257Z-1129790 at c117234c: C007 CONFIRM_FAIL, annual Sharpe 0.08 against 1.245",
    3: "20261113T063506Z-1216563 at 339c2b91: C010 CONFIRM_FAIL, annual Sharpe 0.138 against 1.388",
}
# The variable groups that read the series ``signal_lab.hold`` attaches (positioning, depth, spot bars).
ATTACHED_GROUPS = frozenset({"positioning", "depth", "spot"})


# --- L1 ----------------------------------------------------------------------------------------------------------

def _capped(scores: Mapping[str, float]) -> dict[str, float]:
    """Shares of one side in proportion to ``scores``, none above :data:`NAME_CAP`; equal shares when the side is
    too small for the cap to be met."""
    if not scores:
        return {}
    if len(scores) * NAME_CAP < 1:
        return dict.fromkeys(scores, 1 / len(scores))
    fixed: dict[str, float] = {}
    free = dict(scores)
    while True:
        room = 1 - NAME_CAP * len(fixed)
        total = sum(free.values())
        over = [s for s, v in free.items() if v / total * room > NAME_CAP + 1e-12]
        if not over:
            return {**dict.fromkeys(fixed, NAME_CAP), **{s: v / total * room for s, v in free.items()}}
        for s in over:
            fixed[s] = free.pop(s)


def rank_weights(values: Mapping[str, float], *, long_high: bool) -> dict[str, float]:
    """Weights over every ranked coin: long one side of the middle rank and short the other, in proportion to the
    distance from it, each side summing to one. Empty under :data:`signal_lab.MIN_NAMES` coins."""
    if len(values) < lab.MIN_NAMES:
        return {}
    order = sorted(values, key=lambda s: (values[s], s))
    middle = (len(order) + 1) / 2
    scores = {s: (position - middle) * (1 if long_high else -1) for position, s in enumerate(order, start=1)}
    longs = _capped({s: v for s, v in scores.items() if v > 0})
    shorts = _capped({s: -v for s, v in scores.items() if v < 0})
    return {**longs, **{s: -w for s, w in shorts.items()}}


def book(read: lab.Variable, direction: Direction) -> Callable[..., dict[str, float]]:
    """A ``cross_section_basket.simulate`` weigher: L1's weights on ``read``, in the direction of the day."""
    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        way = direction(day)
        if way == 0:
            return {}
        values = {s: v for s in members if (v := read(market, s, day)) is not None}
        return rank_weights(values, long_high=way > 0)
    return weights


# --- L8: the risk-matched book -------------------------------------------------------------------------------------

def risk_weights(values: Mapping[str, float], vols: Mapping[str, float], betas: Mapping[str, float],
                 *, long_high: bool, funding: Mapping[str, float | None] | None = None,
                 min_names: int | None = None, min_side: int | None = None) -> dict[str, float]:
    """L1's sides with each coin's score divided by its volatility, so a wild coin carries no more risk than a quiet
    one; then the book's leftover sensitivity to Bitcoin is offset with a Bitcoin position. Coins without a
    volatility or a beta are not held.

    ``funding`` (L9) is each coin's funding over the last seven days. A coin is left out of the side it ranks on when
    holding it there would pay more than :data:`FUNDING_FLOOR` a week at that rate — a long in a coin with high
    positive funding, a short in one with deeply negative funding. Ranks are taken before the filter, so leaving a
    coin out does not move another across the middle; a side left with under :data:`MIN_SIDE` coins makes the book
    flat.

    ``min_names`` and ``min_side`` stand in for :data:`signal_lab.MIN_NAMES` and :data:`MIN_SIDE` on a tier too small
    for them (``top10_door``, section 215); left out, every recorded book is built as it always was."""
    usable = {s: v for s, v in values.items() if vols.get(s) and betas.get(s) is not None}
    if len(usable) < (lab.MIN_NAMES if min_names is None else min_names):
        return {}
    order = sorted(usable, key=lambda s: (usable[s], s))
    middle = (len(order) + 1) / 2
    scores = {s: (position - middle) * (1 if long_high else -1) / vols[s] for position, s in enumerate(order, start=1)}
    if funding is not None:
        def pays(symbol: str, score: float) -> bool:
            rate = funding.get(symbol)
            return rate is not None and (rate if score > 0 else -rate) > FUNDING_FLOOR
        scores = {s: v for s, v in scores.items() if v == 0 or not pays(s, v)}
        if min(sum(1 for v in scores.values() if v > 0),
               sum(1 for v in scores.values() if v < 0)) < (MIN_SIDE if min_side is None else min_side):
            return {}
    longs = _capped({s: v for s, v in scores.items() if v > 0})
    shorts = _capped({s: -v for s, v in scores.items() if v < 0})
    weights = {**longs, **{s: -w for s, w in shorts.items()}}
    exposure = sum(w * betas[s] for s, w in weights.items())
    weights[HEDGE] = weights.get(HEDGE, 0.0) - exposure
    return weights


def risk_book(read: lab.Variable, direction: Direction, *, funding_aware: bool = False,
              min_names: int | None = None, min_side: int | None = None) -> Callable[..., dict[str, float]]:
    """A weigher for L8, and with ``funding_aware`` for L9: the 30-day volatility, the 30-day beta to Bitcoin and
    (L9) the last seven days' funding are read at the decision. ``min_names`` and ``min_side`` are
    :func:`risk_weights`'s."""
    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        way = direction(day)
        if way == 0:
            return {}
        values = {s: v for s in members if (v := read(market, s, day)) is not None}
        vols = {s: bs.FEATURES["vol"](market, s, day, lab.LOOKBACK) for s in values}
        betas = {s: (1.0 if s == HEDGE else bs.FEATURES["beta"](market, s, day, lab.LOOKBACK)) for s in values}
        funding = {s: xsb.trailing_funding(market, s, day, 7) for s in values} if funding_aware else None
        return risk_weights(values, vols, betas, long_high=way > 0, funding=funding,
                            min_names=min_names, min_side=min_side)
    return weights


BOOKS = {"L1": book, "L2": book, "L8": risk_book, "L9": functools.partial(risk_book, funding_aware=True)}


# --- L11: the universe without its tail ----------------------------------------------------------------------------

TAIL_FUNDING_SHARE = 0.90                  # a coin whose |7-day funding| is above this share of the tier's is tail


def without_tail(market: xsb.Market, members: Sequence[str], day: date) -> list[str]:
    """The members that are not tail at ``day``: a coin is tail when it moved :data:`signal_lab.WILD_MOVE` or more in
    a day within the lookback, or when its last seven days' funding is larger in size than
    :data:`TAIL_FUNDING_SHARE` of the members'. The 2026 top thirty holds a handful of such coins and the
    development years' almost none (the universe's character, 2026-11-13); both confirm reads were lost there."""
    funding = {s: xsb.trailing_funding(market, s, day, 7) for s in members}
    sizes = [abs(v) for v in funding.values() if v is not None]
    bar = lab._percentile(sizes, TAIL_FUNDING_SHARE) if len(sizes) >= lab.MIN_NAMES else None
    kept = []
    for symbol in members:
        moves = lab._daily_moves(market, symbol, day, lab.LOOKBACK)
        wild = moves is not None and max(moves) >= lab.WILD_MOVE
        hot = bar is not None and funding[symbol] is not None and abs(funding[symbol]) > bar
        if not wild and not hot:
            kept.append(symbol)
    return kept


def tail_out(build: Callable[..., Callable[..., dict[str, float]]]) -> Callable[..., Callable[..., dict[str, float]]]:
    """A logic's book built on the members left after :func:`without_tail`."""
    def builder(read: lab.Variable, direction: Direction) -> Callable[..., dict[str, float]]:
        inner = build(read, direction)

        def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                    *, seed: str | None = None) -> dict[str, float]:
            return inner(market, without_tail(market, members, day), day, signal, seed=seed)
        return weights
    return builder


BOOKS["L9T"] = tail_out(BOOKS["L9"])


# --- the ladder's own accounting ---------------------------------------------------------------------------------

def is_decision(signal: str, day: date, every: int) -> bool:
    """A weekly decision day, and with ``every`` above one only each ``every``-th of them, counted from
    :data:`HOLD_ANCHOR` so the calendar does not depend on where a run starts."""
    return xsb.is_rebalance_day(signal, day) and ((day - HOLD_ANCHOR).days // 7) % every == 0


def simulate_held(market: xsb.Market, signal: str, monthly: Mapping[date, Sequence[str]], *, start: date, end: date,
                  weigher: Callable[..., dict[str, float]], every: int = 1,
                  unit_of: Callable[[str], float] | None = None,
                  leg_of: Callable[[str, date], str] | None = None,
                  blend: float | None = None,
                  members_of: Callable[[date], Sequence[str]] | None = None) -> dict[str, Any]:
    """Daily net returns of a book whose quantities are fixed at each decision and held to the next.

    ``cross_section_basket.simulate`` adds each day's return at the decision's dollar weights, which is a book
    re-set to those weights every day at no cost. On coins that move several hundred percent in a day the two
    differ by tens of points (the first confirm read, 2026-11-13). Here a coin bought at the entry open earns its own
    move from that open, a short that doubles is twice as large the next day, the trade at a decision is the
    difference between the target and what the held position has become, and funding is paid on what the position
    is worth that day. Costs per unit traded are the engine's. The engine itself is not changed: registered screens
    read through it. ``every`` holds each decision for that many weeks (L10: four). ``unit_of`` gives a coin its own
    cost per unit traded (L12); without it every coin pays the engine's, by the same arithmetic as before.
    ``leg_of`` names the leg a coin belongs to at a decision (section 46); each day's row then carries ``legs``,
    the same net split by leg. A trade is charged to the coin's leg at the new decision, or to the leg it leaves
    when it is no longer held. Nothing else changes: without ``leg_of`` the rows are what they always were.
    ``blend`` (L25, section 93): at a decision the book moves only part of the way, holding ``blend`` of what it
    held (coins that left ``members_of`` that day are sold whole) and ``1 - blend`` of the target, each side then
    scaled to the target's own side total; the first decision enters the target. Without it nothing changes."""
    unit = (xsb.cost.DEFAULT_TAKER_FEE_BPS + xsb.cost.DEFAULT_SLIPPAGE_BPS) / 10_000
    held: dict[str, tuple[float, float]] = {}            # coin -> (weight at entry, entry open)
    legs: dict[str, str] = {}                             # coin -> its leg at the decision it is held from
    daily: dict[date, dict[str, float]] = {}
    for day in xsb.held_days(start, end):
        decision = day - timedelta(days=1)
        trade_cost = 0.0
        if is_decision(signal, decision, every):
            target = weigher(market, monthly.get(date(decision.year, decision.month, 1), ()), decision, signal, seed=None)
            now = {s: w * bar.open / entry for s, (w, entry) in held.items()
                   if (bar := (market.bars.get(s) or {}).get(day)) is not None}
            enter = {s: w for s, w in target.items() if (market.bars.get(s) or {}).get(day) is not None}
            if blend is not None and now:
                enter = _blend(now, enter, blend, members_of(decision) if members_of is not None else None)
            if unit_of is None:
                trade_cost = sum(abs(enter.get(s, 0.0) - now.get(s, 0.0)) for s in set(now) | set(enter)) * unit
            else:
                trade_cost = sum(abs(enter.get(s, 0.0) - now.get(s, 0.0)) * unit_of(s) for s in set(now) | set(enter))
            by_leg: dict[str, float] = {}
            if leg_of is not None:
                entering = {s: leg_of(s, decision) for s in enter}
                for s in set(now) | set(enter):
                    leg = entering[s] if s in entering else legs.get(s) or leg_of(s, decision)
                    by_leg[leg] = by_leg.get(leg, 0.0) - abs(enter.get(s, 0.0) - now.get(s, 0.0)) * (
                        unit if unit_of is None else unit_of(s))
                legs = entering
            held = {s: (w, market.bars[s][day].open) for s, w in enter.items()}
        else:
            by_leg = {}
        if not held and not trade_cost:
            continue
        gross = funding = exit_cost = 0.0
        gone: list[str] = []
        for symbol, (w, entry) in held.items():
            bars = market.bars[symbol]
            today, tomorrow = bars.get(day), bars.get(day + timedelta(days=1))
            if today is None:
                gone.append(symbol)
                continue
            own_gross = own_exit = 0.0
            if tomorrow is None:                      # the coin stops here: out at today's close
                own_gross = w * (today.close - today.open) / entry
                own_exit = abs(w) * today.close / entry * (unit if unit_of is None else unit_of(symbol))
                gone.append(symbol)
            else:
                own_gross = w * (tomorrow.open - today.open) / entry
            rate, _known = xsb.funding_on(market, symbol, day)
            own_funding = -w * today.open / entry * rate
            gross, exit_cost, funding = gross + own_gross, exit_cost + own_exit, funding + own_funding
            if leg_of is not None:
                leg = legs[symbol]
                by_leg[leg] = by_leg.get(leg, 0.0) + own_gross - own_exit + own_funding
        for symbol in gone:
            held.pop(symbol)
        daily[day] = {"gross": gross, "cost": trade_cost + exit_cost, "funding": funding,
                      "net": gross - trade_cost - exit_cost + funding}
        if leg_of is not None:
            daily[day]["legs"] = by_leg
    return {"daily": daily}


def _blend(now: Mapping[str, float], target: Mapping[str, float], blend: float,
           members: Sequence[str] | None) -> dict[str, float]:
    """L25's step (section 93): ``blend`` of the held weights (those of coins still in ``members``) and the rest of the
    target, each side scaled back to the target's own total, so the book's size is L22's."""
    kept = {s: w for s, w in now.items() if members is None or s in members}
    mixed = {s: blend * kept.get(s, 0.0) + (1 - blend) * target.get(s, 0.0) for s in set(kept) | set(target)}
    out: dict[str, float] = {}
    for sign in (1, -1):
        want = sum(w for w in target.values() if w * sign > 0)
        have = sum(w for w in mixed.values() if w * sign > 0)
        if want and have:
            out.update({s: w * want / have for s, w in mixed.items() if w * sign > 0})
    return out


ACCOUNTING = {"engine": xsb.simulate, "held": simulate_held, "held4": functools.partial(simulate_held, every=4)}
HOLD_WEEKS = {"engine": 1, "held": 1, "held4": 4}       # how many weeks each accounting holds a decision


# --- the two rungs after the map ---------------------------------------------------------------------------------

def monthly_members(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[date, list[str]]:
    return lab.tier_members(market, span)["top30"]


def stability(years_total_pct: Mapping[str, float]) -> dict[str, Any]:
    """Rung 3 from the yearly returns on total position: their mean against half the entry return, and how many
    are negative."""
    values = list(years_total_pct.values())
    mean = statistics.fmean(values) if values else None
    negative = sum(1 for v in values if v < 0)
    floor = bs.ENTRY_RETURN_TOTAL_PCT * STABILITY_SHARE
    return {"mean_year_total_position_pct": round(mean, 2) if mean is not None else None, "negative_years": negative,
            "floor_pct": floor, "passes": mean is not None and mean >= floor and negative <= MAX_NEGATIVE_YEARS}


def measure(market: xsb.Market, weigher: Callable[..., dict[str, float]], span: tuple[date, date] = SPAN,
            *, simulate: Callable[..., Any] = xsb.simulate, cadence: str = bs.CADENCE,
            monthly: Mapping[date, Sequence[str]] | None = None) -> dict[str, Any]:
    """One book over the span, net of the engine's costs and funding: rung 2 (the entry rule) and rung 3.
    ``cadence`` names the engine signal whose decision days are used (weekly unless a book says otherwise).
    ``monthly`` gives the members by month for a tier of its own (``top10_door``); left out, it is the top thirty."""
    start, end = span
    members = monthly_members(market, span) if monthly is None else monthly
    sim = simulate(market, cadence, members, start=start, end=end, weigher=weigher)
    sharpe, values = bs.annual_sharpe(sim["daily"], start, end)
    report: dict[str, Any] = {"annual_sharpe": sharpe, "sum_pct": round(sum(values) * 100, 2), "months": len(values)}
    report["total_position_annual_pct"] = bs.total_position_annual_pct(report["sum_pct"], report["months"])
    report["clears_entry"] = bs.clears_entry(report)
    years = sorted({d.year for d in sim["daily"]})
    report["years_total_position_pct"] = {
        str(y): round(sum(r["net"] for d, r in sim["daily"].items() if d.year == y) * 100 / bs.POSITION_TOTAL, 2)
        for y in years}
    report["cost_pct"] = round(sum(r.get("cost", 0.0) for r in sim["daily"].values()) * 100, 2)
    report["funding_pct"] = round(sum(r.get("funding", 0.0) for r in sim["daily"].values()) * 100, 2)
    report["stability"] = stability(report["years_total_position_pct"])
    return report


# --- L2 ----------------------------------------------------------------------------------------------------------

def sundays(span: tuple[date, date]) -> list[date]:
    return [d for d in xsb.held_days(span[0] - timedelta(days=1), span[1]) if xsb.is_rebalance_day(bs.CADENCE, d)]


def decision_ics(market: xsb.Market, read: lab.Variable, monthly: Mapping[date, Sequence[str]],
                 span: tuple[date, date] = SPAN) -> dict[date, float]:
    """The variable's rank correlation with the week that follows, per decision that has one."""
    out = {}
    for day in lab.decisions(span, lab.HORIZONS[0]):
        pairs = []
        for symbol in monthly.get(date(day.year, day.month, 1), ()):
            value, forward = read(market, symbol, day), lab.forward_return(market, symbol, day, lab.HORIZONS[0])
            if value is not None and forward is not None:
                pairs.append((value, forward))
        if len(pairs) >= lab.MIN_NAMES and (ic := lab.rank_correlation(pairs)) is not None:
            out[day] = ic
    return out


def learned_signs(ics: Mapping[date, float], labels: Mapping[date, str | None], *,
                  without_year: int | None) -> dict[str, int]:
    """Each scenario's direction: the sign of the mean rank correlation over its decisions, read without the year
    being traded (a decision whose week runs into that year is left out too). Under
    :data:`signal_lab.MIN_DECISIONS` decisions a scenario gets no direction and the book is flat in it."""
    by_label: dict[str, list[float]] = {}
    for day, ic in ics.items():
        label = labels.get(day)
        ends = day + timedelta(days=1 + lab.HORIZONS[0])
        if label is None or (without_year is not None and without_year in (day.year, ends.year)):
            continue
        by_label.setdefault(label, []).append(ic)
    return {label: (0 if len(values) < lab.MIN_DECISIONS else (1 if statistics.fmean(values) > 0 else -1))
            for label, values in sorted(by_label.items())}


def switching(ics: Mapping[date, float], labels: Mapping[date, str | None], years: Sequence[int],
              *, held_out: bool) -> tuple[Direction, dict[str, dict[str, int]]]:
    """The direction of each day, and the signs it came from. ``held_out`` learns a year's signs from the others;
    otherwise one set of signs is learned from every year (in-sample, shown for comparison only)."""
    signs = {str(y): learned_signs(ics, labels, without_year=y if held_out else None) for y in years}

    def direction(day: date) -> int:
        label = labels.get(day)
        return 0 if label is None else signs.get(str(day.year), {}).get(label, 0)
    return direction, signs


shuffled_spells = lab.shuffled_spells       # one placebo construction for the map's axes and L2's scenarios


# --- rung 4 ------------------------------------------------------------------------------------------------------

def confirm_bar(read: int, span: tuple[date, date] = CONFIRM) -> float:
    """The annual Sharpe the ``read``-th confirm read must reach: the one-sided normal bound at alpha / read over the
    span's length, and never under the entry rule's 1.0 (which is what the first read is held to)."""
    years = ((span[1] - span[0]).days + 1) / 365.25
    return round(max(bs.ENTRY_SHARPE, statistics.NormalDist().inv_cdf(1 - CONFIRM_ALPHA / read) / years ** 0.5), 3)


def next_confirm_read() -> dict[str, Any] | None:
    """The registered read that has not been spent or released, or None when there is none or the budget is used."""
    open_reads = [r for r in CONFIRM_READS if r["read"] not in CONFIRM_DONE and not r.get("released")]
    if not open_reads or len(CONFIRM_DONE) >= CONFIRM_BUDGET:
        return None
    return open_reads[0]


def _confirm_frame(market: xsb.Market, entry: Mapping[str, Any]):
    """The candidate's variable and its direction by day over the confirm span. Labels are read on the whole history
    up to the span's end, so a decision in 2025 is compared with the weeks before it."""
    candidate = CANDIDATES[entry["candidate"]]
    if candidate["logic"] != "L2":             # one direction: nothing is read from a scenario
        way = 1 if candidate["long"] == "high" else -1
        return lab.variables()[candidate["variable"]][1], (lambda _day: way), {}
    whole = (SPAN[0], CONFIRM[1])
    days = sundays(whole)
    labels = {day: row.get(candidate["axis"])
              for day, row in lab.scenario_labels(market, monthly_members(market, whole), days, whole).items()}
    signs = dict(entry["signs"])

    def direction(day: date) -> int:
        label = labels.get(day)
        return 0 if label is None else signs.get(label, 0)
    return lab.variables()[candidate["variable"]][1], direction, labels


def confirm_counts(market: xsb.Market, entry: Mapping[str, Any]) -> dict[str, Any]:
    """What the read will stand on, with no return in it: the decisions in the span, how many carry each label (L2),
    how many coins the variable ranks, and how many the book would hold on each side."""
    candidate = CANDIDATES[entry["candidate"]]
    read, direction, labels = _confirm_frame(market, entry)
    monthly = monthly_members(market, CONFIRM)
    every = HOLD_WEEKS[candidate.get("accounting", "engine")]
    days = [d for d in sundays(CONFIRM) if CONFIRM[0] - timedelta(days=1) <= d <= CONFIRM[1]
            and is_decision(bs.CADENCE, d, every)]
    build = BOOKS[candidate["logic"]](read, direction)
    ranked, longs, shorts = [], [], []
    for d in days:
        members = monthly.get(date(d.year, d.month, 1), ())
        ranked.append(sum(1 for s in members if read(market, s, d) is not None))
        weights = {s: w for s, w in build(market, members, d, bs.CADENCE).items() if s != HEDGE or s in members}
        longs.append(sum(1 for w in weights.values() if w > 0))
        shorts.append(sum(1 for w in weights.values() if w < 0))
    out: dict[str, Any] = {
        "decisions": len(days), "hold_weeks": every,
        "coins_ranked": {"min": min(ranked), "median": statistics.median(ranked), "max": max(ranked),
                         "decisions_under_the_floor": sum(1 for n in ranked if n < lab.MIN_NAMES)},
        "coins_held": {"long_min": min(longs), "long_median": statistics.median(longs), "short_min": min(shorts),
                       "short_median": statistics.median(shorts),
                       "flat_decisions": sum(1 for a, b in zip(longs, shorts) if a == 0 and b == 0)},
        "last_day_in_market": lab.last_day(market).isoformat()}
    if labels:
        by_label: dict[str, int] = {}
        for d in days:
            by_label[str(labels.get(d))] = by_label.get(str(labels.get(d)), 0) + 1
        out["by_label"] = dict(sorted(by_label.items()))
    return out


def confirm(market: xsb.Market, entry: Mapping[str, Any], *, simulate: Callable[..., Any] | None = None) -> dict[str, Any]:
    """The one read: the candidate as registered over the confirm span, net of costs, against the bar of its read
    number. Beside it, deciding nothing: for a switching book the two never-switching ones, for a one-direction book
    the same logic built on random variables."""
    candidate = CANDIDATES[entry["candidate"]]
    simulate = simulate or ACCOUNTING[candidate.get("accounting", "engine")]
    build = BOOKS[candidate["logic"]]
    read, direction, _ = _confirm_frame(market, entry)
    report = measure(market, build(read, direction), CONFIRM, simulate=simulate)
    bar = confirm_bar(entry["read"])
    sharpe = report["annual_sharpe"]
    out = {"read": entry["read"], "of": CONFIRM_BUDGET, "candidate": entry["candidate"],
           "bar_annual_sharpe": bar, "verdict": "CONFIRM_PASS" if sharpe is not None and sharpe >= bar else "CONFIRM_FAIL",
           **report}
    if candidate["logic"] == "L2":
        out["signs"] = dict(entry["signs"])
        out["never_switching_books"] = {
            name: measure(market, build(read, lambda _day, way=way: way), CONFIRM, simulate=simulate)["annual_sharpe"]
            for name, way in (("always_long_high", 1), ("always_long_low", -1))}
    else:
        names = list(lab.controls())
        picked = names[:RANDOM_BOOKS] + names[lab.CONTROLS_WEEKLY:lab.CONTROLS_WEEKLY + RANDOM_BOOKS]
        sharpes = [measure(market, build(lab.controls()[name][1], lambda _day: 1), CONFIRM, simulate=simulate)["annual_sharpe"]
                   for name in picked]
        out["random_books_same_logic"] = {
            **_spread(sharpes),
            "at_or_above_this_book": sum(1 for v in sharpes if v is not None and sharpe is not None and v >= sharpe)}
    return out


# --- the book sweep: which variables make a book at all? ------------------------------------------------------------

SWEEP_LOGIC, SWEEP_ACCOUNTING = "L9T", "held4"       # the logic and accounting of the best book so far (C010)
SWEEP_NULLS = 600                          # random-variable books: enough for a p under what the correction asks of 60
# Section 76: the registry passed 60, so the cap is held where a family is read, not by the registry's size. A family
# of more books than this could not pass a book that beat every null (1 / 601 >= 0.10 / 61).
FAMILY_MAX = 60
SWEEP_NULLS_ROUND_6 = 300                  # the sweep of round 6 read these; they are the same books, by name, among the 400


def null_variables(count: int = SWEEP_NULLS) -> dict[str, tuple[str, lab.Variable]]:
    """Random variables for the sweep's null, half redrawn weekly and half fixed per coin, on seeds of their own
    (not the map's controls)."""
    half = count // 2
    out = {f"null_week_{k:03d}": ("null", lab._control("week", 1000 + k)) for k in range(half)}
    out.update({f"null_fixed_{k:03d}": ("null", lab._control("fixed", 1000 + k)) for k in range(count - half)})
    return out


def sweep(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]], span: tuple[date, date] = SPAN,
          *, simulate: Callable[..., Any] | None = None, accounting: str = SWEEP_ACCOUNTING,
          legs: bool = False) -> dict[str, Any]:
    """Every variable in ``names`` built into the same book. The side it is long is the sign of its own mean rank
    correlation with the following week on the span — the same rule for a real variable and for a random one, so a
    random book gets the same benefit of picking its better-looking side. ``accounting`` holds the same book another
    way (round 64: ``held``, decided every week); the default is the recorded sweep's. ``legs`` adds each book's
    split into price, funding and cost (:func:`book_legs`, round 65); the other fields are what they always were."""
    simulate = simulate or ACCOUNTING[accounting]
    monthly = monthly_members(market, span)
    out: dict[str, Any] = {}
    for name, (group, read) in names.items():
        ics = decision_ics(market, read, monthly, span)
        if len(ics) < lab.MIN_DECISIONS:
            out[name] = {"group": group, "skipped": "ranked at too few decisions"}
            continue
        mean = statistics.fmean(ics.values())
        way = 1 if mean > 0 else -1
        seen: dict[str, Any] = {}

        def kept(*a: Any, _simulate: Callable[..., Any] = simulate, _seen: dict[str, Any] = seen, **k: Any) -> Any:
            _seen["sim"] = _simulate(*a, **k)
            return _seen["sim"]

        report = measure(market, BOOKS[SWEEP_LOGIC](read, lambda _day, way=way: way), span,
                         simulate=kept if legs else simulate)
        out[name] = {"group": group, "long": "high" if way > 0 else "low", "mean_rank_correlation": round(mean, 4),
                     "decisions_ranked": len(ics), "annual_sharpe": report["annual_sharpe"],
                     "total_position_annual_pct": report["total_position_annual_pct"],
                     "clears_entry": report["clears_entry"], "negative_years": report["stability"]["negative_years"],
                     "funding_pct": report["funding_pct"]}
        if legs:
            out[name]["legs"] = book_legs(seen["sim"]["daily"], span)
    return out


def sweep_reading(real: Mapping[str, Mapping[str, Any]], null: Mapping[str, Mapping[str, Any]], *, q: float = 0.10) -> dict[str, Any]:
    """Each real book beside the null books: its p is the share of null books at or above it. The books that count
    are the ones that survive Benjamini–Hochberg at ``q``; the number under 0.05 is shown beside what chance gives."""
    nulls = sorted(v["annual_sharpe"] for v in null.values() if v.get("annual_sharpe") is not None)
    rows, exact = [], {}
    for name, body in real.items():
        sharpe = body.get("annual_sharpe")
        if sharpe is None or not nulls:
            continue
        exact[name] = (1 + sum(1 for v in nulls if v >= sharpe)) / (1 + len(nulls))
        rows.append({"variable": name, **{k: body[k] for k in ("group", "long", "annual_sharpe", "total_position_annual_pct",
                                                               "clears_entry", "negative_years")}, "p": round(exact[name], 4)})
    # Section 72: the comparison is on the p before rounding; the printed p stays at four places. Rounding had capped
    # the top-30 family at 58 books where the test's inequality allows 60, and had moved no recorded verdict.
    rows.sort(key=lambda r: (r["p"], -r["annual_sharpe"], r["variable"]))   # same order: 1/(nulls + 1) > 0.0001
    cutoff = max((i for i, r in enumerate(rows, start=1) if exact[r["variable"]] <= q * i / len(rows)), default=0)
    return {"books": len(rows), "null_books": len(nulls),
            "null": {"mean": round(statistics.fmean(nulls), 3), "p95": nulls[int(0.95 * (len(nulls) - 1))], "max": nulls[-1],
                     "share_clearing_sharpe_1": round(sum(1 for v in nulls if v >= bs.ENTRY_SHARPE) / len(nulls), 4)} if nulls else None,
            "p_under_0.05": sum(1 for r in rows if r["p"] < 0.05), "expected_under_0.05_by_chance": round(0.05 * len(rows), 2),
            "q": q, "survive_benjamini_hochberg": rows[:cutoff], "all": rows}


# The sweep, one group at a time (section 44). Round 6 loaded positioning, depth and spot together; with both tiers'
# positioning files on disk that load no longer fits the sandbox, and the premium has a door of its own.
SWEEP_BARS_GROUPS = frozenset({"price_volume", "funding", "coin_character", "trade_flow"})
SWEEP_ALONE = {"positioning": "hold_positioning", "spot": "hold_spot", "premium": "hold_premium",
               "spot_flow": "hold_spot_flow",      # section 67
               "hourly": "hold_hourly"}            # section 87
SWEEP_ROW_KEYS = ("long", "annual_sharpe", "total_position_annual_pct", "decisions_ranked")


def sweep_market(cache: Path, wanted: set[str]) -> xsb.Market | None:
    """The market a sweep of ``wanted`` reads and nothing else. Raises ``ValueError`` for a set with no loader: a
    group whose series are not attached would come back "ranked at too few decisions" and look like a result."""
    if wanted <= SWEEP_BARS_GROUPS | {"null"}:
        return lab.hold(cache, attach=False, flow="trade_flow" in wanted)
    if len(wanted) == 1 and next(iter(wanted)) in SWEEP_ALONE:
        return getattr(lab, SWEEP_ALONE[next(iter(wanted))])(cache)
    raise ValueError(f"no loader for {sorted(wanted)}: {sorted(SWEEP_ALONE)} are swept alone, depth has no loader of its own")


def sweep_matches(earlier: Mapping[str, Mapping[str, Any]], later: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The books both runs built whose numbers differ, by name. Empty when the later run reproduces the earlier."""
    return sorted(name for name in set(earlier) & set(later)
                  if any(earlier[name].get(k) != later[name].get(k) for k in SWEEP_ROW_KEYS))


def sweep_family(earlier: Mapping[str, Mapping[str, Any]], later: Mapping[str, Mapping[str, Any]],
                 null: Mapping[str, Mapping[str, Any]], *, q: float = 0.10) -> dict[str, Any]:
    """Every book ever swept beside ONE null set. ``earlier`` are the books of the first sweep as recorded, ``later``
    the books of the re-run groups (old and new variables); a book in both must agree, or nothing is read. Each
    row says whether its variable is new, and how many decisions ranked it."""
    differ = sweep_matches(earlier, later)
    if differ:
        return {"refused": "a re-run book differs from its record", "differ": differ}
    books = {**earlier, **later}
    reading = sweep_reading(books, null, q=q)
    for row in reading["all"]:
        row["new"] = row["variable"] not in earlier
        row["decisions_ranked"] = books[row["variable"]].get("decisions_ranked")
    skipped = sorted(name for name, body in books.items() if body.get("skipped"))
    return {**reading, "new_books": sum(1 for r in reading["all"] if r["new"]), "skipped": skipped,
            "new_p_under_0.05": sum(1 for r in reading["all"] if r["new"] and r["p"] < 0.05),
            "new_survivors": [r["variable"] for r in reading["survive_benjamini_hochberg"] if r["new"]]}


# --- a lead from the sweep, before any hypothesis form (section 45) -----------------------------------------------

# The book the sweep read, exactly: its variable and the side the sweep chose. Nothing here is a variant of it.
LEADS = {"spread_change_30": {"long": "low", "group": "price_volume"},
         # Section 68: round 49's map lead, the side its cell names. Laid beside every book closed, struck or left
         # alone on this tier that has values (the strikes on every tier, by code) and the perp's own trade size,
         # whose lead was bound by its book (section 48.1); the rule reads all of them, sizes only (section 58.2).
         "spot_trade_size_30": {"long": "high", "group": "spot_flow",
                                "kin": tuple(sorted(n for (t, n) in lab.SPREAD_NO_BOOK if t == "*")) + ("trade_size_30",)}}
# Books the lead's positions are laid beside, each long its LOW side in the sweep's logic. The rule reads the first:
# the closed volatility cluster's book (C010). The rest are printed for the form's "nearest record" line.
LEAD_KIN = ("idio_vol_30", "vol_30", "illiquidity_30", "momentum_30", "spread_30")
LEAD_KIN_MAX = 0.5                         # a median position overlap of this size, either sign, is the same book


def _cosine(a: Mapping[str, float], b: Mapping[str, float]) -> float | None:
    dot = sum(w * b.get(s, 0.0) for s, w in a.items())
    size = math.sqrt(sum(w * w for w in a.values())) * math.sqrt(sum(w * w for w in b.values()))
    return dot / size if size > 0 else None


def lead_check(market: xsb.Market, name: str, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """What a lead's book holds, decision by decision, with no return read: how many of its coins share a value (a
    tie is broken by the coin's name, which is not the variable), how much of the book those coins carry, and how
    alike its positions are to each reference book's (the cosine of the two books' coin weights, hedge left out)."""
    registry, monthly = lab.variables(), monthly_members(market, span)
    read = registry[name][1]
    way = 1 if LEADS[name]["long"] == "high" else -1
    own = BOOKS[SWEEP_LOGIC](read, lambda _day: way)
    listed = LEADS[name].get("kin")
    kin_names = tuple(listed) if listed else LEAD_KIN
    others = {kin: BOOKS[SWEEP_LOGIC](registry[kin][1], lambda _day: -1) for kin in kin_names}
    rows: dict[str, list[float]] = {"zero_share": [], "tied_share": [], "tied_weight_share": [], "coins_held": []}
    alike: dict[str, list[float]] = {kin: [] for kin in kin_names}
    dated: list[list[Any]] = []
    decisions = 0
    for day in xsb.held_days(*span):
        decision = day - timedelta(days=1)
        if not is_decision(bs.CADENCE, decision, HOLD_WEEKS[SWEEP_ACCOUNTING]):
            continue
        members = monthly.get(date(decision.year, decision.month, 1), ())
        weights = {s: w for s, w in own(market, members, decision, bs.CADENCE, seed=None).items() if s != HEDGE}
        if not weights:
            continue
        decisions += 1
        values = {s: v for s in without_tail(market, members, decision) if (v := read(market, s, decision)) is not None}
        seen: dict[float, int] = {}
        for v in values.values():
            seen[v] = seen.get(v, 0) + 1
        tied = {s for s, v in values.items() if seen[v] > 1}
        gross = sum(abs(w) for w in weights.values())
        rows["zero_share"].append(sum(1 for v in values.values() if v == 0) / len(values))
        rows["tied_share"].append(len(tied) / len(values))
        rows["tied_weight_share"].append(sum(abs(w) for s, w in weights.items() if s in tied) / gross)
        rows["coins_held"].append(float(len(weights)))
        dated.append([decision.isoformat(), round(rows["tied_share"][-1], 4), round(rows["tied_weight_share"][-1], 4)])
        for kin, build in others.items():
            other = {s: w for s, w in build(market, members, decision, bs.CADENCE, seed=None).items() if s != HEDGE}
            if (value := _cosine(weights, other)) is not None:
                alike[kin].append(value)
    def middle(values: Sequence[float]) -> float | None:
        return round(statistics.median(values), 4) if values else None
    kin = {k: {"decisions": len(v), "median": middle(v), "share_positive": round(sum(1 for x in v if x > 0) / len(v), 3) if v else None}
           for k, v in alike.items()}
    if listed:                     # section 68: every listed book is read by the rule
        hit = sorted(k for k, v in kin.items() if v["median"] is not None and abs(v["median"]) >= LEAD_KIN_MAX)
        rule = {"beside": list(kin_names), "threshold": LEAD_KIN_MAX, "kin": bool(hit), "rebuilds": hit}
    else:
        first = kin[LEAD_KIN[0]]["median"]
        rule = {"beside": LEAD_KIN[0], "threshold": LEAD_KIN_MAX, "kin": first is not None and abs(first) >= LEAD_KIN_MAX}
    return {"lead": name, "long": LEADS[name]["long"], "logic": SWEEP_LOGIC, "decisions_with_a_book": decisions,
            "medians": {k: middle(v) for k, v in rows.items()},
            "largest": {k: round(max(v), 4) if v else None for k, v in rows.items() if k != "coins_held"},
            "by_decision": dated,          # [decision, tied share of coins, tied share of weight]
            "position_overlap": kin, "kin_rule": rule, "reads_returns": False}


LEAD_LEGS = ("untied", "tied", "hedge")
LEAD_UNTIED_SHARE = 0.5                    # of the book's net the untied coins must carry for the lead to be about the variable


def lead_attribution(market: xsb.Market, name: str, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The swept book's own net return split by leg: the coins whose value another coin shares at the decision
    (ordered by name, not by the variable), the coins with a value of their own, and the hedge coin. The same
    book, the same accounting, one run; the legs sum to the book's net day by day or nothing is returned."""
    registry, monthly = lab.variables(), monthly_members(market, span)
    read = registry[name][1]
    way = 1 if LEADS[name]["long"] == "high" else -1
    weigher = BOOKS[SWEEP_LOGIC](read, lambda _day: way)
    tied_at: dict[date, set[str]] = {}

    def leg_of(symbol: str, decision: date) -> str:
        if symbol == HEDGE:
            return "hedge"
        if decision not in tied_at:
            members = monthly.get(date(decision.year, decision.month, 1), ())
            values = {s: v for s in without_tail(market, members, decision) if (v := read(market, s, decision)) is not None}
            seen: dict[float, int] = {}
            for v in values.values():
                seen[v] = seen.get(v, 0) + 1
            tied_at[decision] = {s for s, v in values.items() if seen[v] > 1}
        return "tied" if symbol in tied_at[decision] else "untied"

    sim = ACCOUNTING[SWEEP_ACCOUNTING](market, bs.CADENCE, monthly, start=span[0], end=span[1], weigher=weigher, leg_of=leg_of)
    daily = sim["daily"]
    worst = max((abs(sum(row["legs"].values()) - row["net"]) for row in daily.values()), default=0.0)
    if worst > 1e-9:
        return {"refused": "the legs do not sum to the book's net", "largest_gap": worst}
    sharpe, months = bs.annual_sharpe(daily, *span)
    total = sum(months)
    years = sorted({d.year for d in daily})
    pct = lambda value: round(value * 100 / bs.POSITION_TOTAL, 2)                                  # noqa: E731
    legs = {leg: {"total_pct": pct(sum(row["legs"].get(leg, 0.0) for row in daily.values())),
                  "by_year_pct": {str(y): pct(sum(row["legs"].get(leg, 0.0) for d, row in daily.items() if d.year == y))
                                  for y in years}} for leg in LEAD_LEGS}
    book_total = pct(sum(row["net"] for row in daily.values()))
    untied = legs["untied"]["total_pct"]
    share = round(untied / book_total, 4) if book_total > 0 else None
    return {"lead": name, "long": LEADS[name]["long"], "logic": SWEEP_LOGIC, "accounting": SWEEP_ACCOUNTING,
            "annual_sharpe": sharpe, "total_position_annual_pct": bs.total_position_annual_pct(round(total * 100, 2), len(months)),
            "book_total_pct": book_total,
            "book_by_year_pct": {str(y): pct(sum(row["net"] for d, row in daily.items() if d.year == y)) for y in years},
            "legs": legs, "largest_gap": worst, "decisions_named": len(tied_at),
            "rule": {"untied_share_of_net": share, "threshold": LEAD_UNTIED_SHARE,
                     "about_the_variable": share is not None and share >= LEAD_UNTIED_SHARE}}


# --- the transfer check: does a book that looks good on earlier years earn in the next one? ---------------------

# (the years a book's side is chosen and its Sharpe is ranked on, the year it is then read on). All inside development.
TRANSFER_SPLITS: tuple[tuple[tuple[date, date], tuple[date, date]], ...] = (
    ((date(2020, 1, 1), date(2021, 12, 31)), (date(2022, 1, 1), date(2022, 12, 31))),
    ((date(2020, 1, 1), date(2022, 12, 31)), (date(2023, 1, 1), date(2023, 12, 31))),
    ((date(2020, 1, 1), date(2023, 12, 31)), (date(2024, 1, 1), date(2024, 12, 31))),
)
TRANSFER_DRAWS = 2000                      # sets of null books the size of the real set, for the carry statistic's p
TRANSFER_MIN_BOOKS = 8                     # books with both values a split needs before its carry is computed
TRANSFER_ALPHA = 0.05


def transfer(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]],
             splits: Sequence[tuple[tuple[date, date], tuple[date, date]]] = TRANSFER_SPLITS,
             *, simulate: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Every variable built into the sweep's book once per split: its side is the sign of its mean rank correlation
    on the earlier years **only**, and that one book is measured on the earlier years and on the year after."""
    simulate = simulate or ACCOUNTING[SWEEP_ACCOUNTING]
    members = {span: monthly_members(market, span) for pair in splits for span in pair}
    out: dict[str, Any] = {}
    for name, (group, read) in names.items():
        rows: list[dict[str, Any] | None] = []
        for before, after in splits:
            ics = decision_ics(market, read, members[before], before)
            if len(ics) < lab.MIN_DECISIONS:
                rows.append(None)
                continue
            mean = statistics.fmean(ics.values())
            way = 1 if mean > 0 else -1
            weigher = BOOKS[SWEEP_LOGIC](read, lambda _day, way=way: way)
            early, late = measure(market, weigher, before, simulate=simulate), measure(market, weigher, after, simulate=simulate)
            later = decision_ics(market, read, members[after], after)
            rows.append({"long": "high" if way > 0 else "low", "train_rank_correlation": round(mean, 4),
                         "test_rank_correlation": round(statistics.fmean(later.values()), 4) if later else None,
                         "train_sharpe": early["annual_sharpe"], "train_clears_entry": early["clears_entry"],
                         "test_sharpe": late["annual_sharpe"], "test_total_position_pct": late["total_position_annual_pct"]})
        out[name] = {"group": group, "splits": rows}
    return out


def _carry(books: Sequence[Mapping[str, Any]], count: int) -> float | None:
    """Across books, the rank correlation between the earlier years' Sharpe and the next year's; the mean over the
    splits that have enough books."""
    values = []
    for k in range(count):
        pairs = [(row["train_sharpe"], row["test_sharpe"]) for row in (b["splits"][k] for b in books)
                 if row and row["train_sharpe"] is not None and row["test_sharpe"] is not None]
        if len(pairs) >= TRANSFER_MIN_BOOKS and (value := lab.rank_correlation(pairs)) is not None:
            values.append(value)
    return statistics.fmean(values) if values else None


def _cells(books: Mapping[str, Mapping[str, Any]], *, passed: bool | None = None) -> dict[str, Any]:
    """The (book, split) cells, all of them or the ones whose earlier years did or did not clear the entry rule:
    how many, and what the year after gave."""
    rows = [row for b in books.values() for row in b["splits"]
            if row and row["test_total_position_pct"] is not None and (passed is None or row["train_clears_entry"] is passed)]
    sharpes = [row["test_sharpe"] for row in rows if row["test_sharpe"] is not None]
    agree = [row for row in rows if row["test_rank_correlation"] is not None]
    return {"cells": len(rows),
            "test_total_position_pct_mean": round(statistics.fmean(r["test_total_position_pct"] for r in rows), 2) if rows else None,
            "test_sharpe_mean": round(statistics.fmean(sharpes), 3) if sharpes else None,
            "test_year_positive_share": round(sum(1 for r in rows if r["test_total_position_pct"] > 0) / len(rows), 3) if rows else None,
            "rank_correlation_keeps_its_sign_share": round(sum(
                1 for r in agree if (r["train_rank_correlation"] > 0) == (r["test_rank_correlation"] > 0)) / len(agree), 3) if agree else None}


def transfer_reading(real: Mapping[str, Mapping[str, Any]], null: Mapping[str, Mapping[str, Any]],
                     *, draws: int = TRANSFER_DRAWS, seed: str = "transfer") -> dict[str, Any]:
    """The real books' carry beside sets of null books of the same size (its p is the share of sets at or above it),
    and what the year after gave the books that had cleared the entry rule, beside the null books that had and the
    null books as a whole. The verdict is fixed in the proposal, not here."""
    count = max((len(b["splits"]) for b in real.values()), default=0)
    used = [b for b in real.values() if any(b["splits"])]
    value = _carry(used, count)
    pool, sets = list(null.values()), []
    if value is not None and len(pool) >= len(used):
        for i in range(draws):
            drawn = _carry(random.Random(f"{seed}:{i}").sample(pool, len(used)), count)
            if drawn is not None:
                sets.append(drawn)
    ordered = sorted(sets)
    out: dict[str, Any] = {
        "books": len(used), "null_books": len(pool), "splits": count,
        "carry": None if value is None else round(value, 4),
        "carry_by_split": [None if (v := _carry([{"splits": [b["splits"][k]]} for b in used], 1)) is None else round(v, 4)
                           for k in range(count)],
        "null_sets": len(sets),
        "null_carry": {"mean": round(statistics.fmean(ordered), 4), "p95": round(ordered[int(0.95 * (len(ordered) - 1))], 4),
                       "max": round(ordered[-1], 4)} if ordered else None,
        "p": round((1 + sum(1 for v in sets if v >= value)) / (1 + len(sets)), 4) if sets else None,
        "real": {"all": _cells(real), "cleared_entry_before": _cells(real, passed=True), "did_not": _cells(real, passed=False)},
        "null": {"all": _cells(null), "cleared_entry_before": _cells(null, passed=True), "did_not": _cells(null, passed=False)},
        "real_cells_that_cleared_entry_before": sorted(
            ({"variable": name, "split": k + 1, **{f: row[f] for f in ("long", "train_sharpe", "test_sharpe", "test_total_position_pct")}}
             for name, b in real.items() for k, row in enumerate(b["splits"]) if row and row["train_clears_entry"]),
            key=lambda r: (r["split"], -r["train_sharpe"]))}
    return out


# --- rung 2's added conditions (round 8) -------------------------------------------------------------------------

LATER_YEARS = tuple(after[0].year for _, after in TRANSFER_SPLITS)     # 2022, 2023, 2024: each read after the years before it
LATER_MAX_NEGATIVE = 1
NULL_ALPHA = 0.05                          # divided by the number of candidates a round registers


def later_years(years_total_pct: Mapping[str, float]) -> dict[str, Any]:
    """Rung 2(b): the book's return in each of :data:`LATER_YEARS`, every one of them decided on the years before it.
    Their mean must reach the stability floor and at most :data:`LATER_MAX_NEGATIVE` may be negative. For a book
    with nothing fitted this is its yearly returns again; the weight is on the p beside its null books."""
    values = [years_total_pct.get(str(y)) for y in LATER_YEARS]
    floor = bs.ENTRY_RETURN_TOTAL_PCT * STABILITY_SHARE
    if any(v is None for v in values):
        return {"years": dict(zip(map(str, LATER_YEARS), values)), "floor_pct": floor, "passes": False}
    mean, negative = statistics.fmean(values), sum(1 for v in values if v < 0)
    return {"years": dict(zip(map(str, LATER_YEARS), values)), "mean_pct": round(mean, 2), "negative": negative,
            "floor_pct": floor, "passes": mean >= floor and negative <= LATER_MAX_NEGATIVE}


def beside_nulls(value: float | None, nulls: Sequence[float | None], *, candidates: int = 1) -> dict[str, Any]:
    """Rung 2(c): the share of null books at or above the book, against :data:`NULL_ALPHA` over the round's
    candidates."""
    kept = sorted(v for v in nulls if v is not None)
    if value is None or not kept:
        return {"null_books": len(kept), "p": None, "alpha": NULL_ALPHA / candidates, "passes": False}
    p = (1 + sum(1 for v in kept if v >= value)) / (1 + len(kept))
    return {"null_books": len(kept), "p": round(p, 4), "alpha": NULL_ALPHA / candidates,
            "null": {"mean": round(statistics.fmean(kept), 3), "p95": kept[int(0.95 * (len(kept) - 1))], "max": kept[-1]},
            "passes": p < NULL_ALPHA / candidates}


# --- L12: the listing book (round 8, hypothesis H-L1) ------------------------------------------------------------

LISTING_ARCHIVE_START = date(2020, 1, 31)  # a first bar on or before it is the archive beginning, not a listing
LISTING_AGE = (7, 63)                      # days since the first bar at the decision: the second week through the ninth
LISTING_VOLUME_DAYS = 7
LISTING_VOLUME_FLOOR = 10_000_000.0        # median daily quote volume over those days, in dollars
LISTING_SLIPPAGE_BPS = 21.0                # STRESSED_COIN_COST_V0.1: the median at a 50k leg on a stressed day
LISTING_PLACEBOS = 300
LISTING_MIN_ACTIVE_SHARE = 0.6             # of the span's decisions the book must hold something at, or it is not measured
LISTING_MIN_FUNDING_KNOWN = 0.9            # of the eligible coin-decisions must have funding on file, or it is not measured
LISTING_MIN_EVENTS = 150


def listing_unit(symbol: str) -> float:
    """Cost per unit traded: the engine's taker fee, and for every coin but the hedge the stressed slippage."""
    slippage = xsb.cost.DEFAULT_SLIPPAGE_BPS if symbol == HEDGE else LISTING_SLIPPAGE_BPS
    return (xsb.cost.DEFAULT_TAKER_FEE_BPS + slippage) / 10_000


def _first_decision(first: date) -> date:
    day = first + timedelta(days=LISTING_AGE[0])
    while not xsb.is_rebalance_day(bs.CADENCE, day):
        day += timedelta(days=1)
    return day


class ListingPools:
    """Per decision day, read from that day and earlier: the coins in the listing window, the seasoned coins a
    placebo may draw from, and the listing-window coins left out for having no funding on file."""

    def __init__(self, market: xsb.Market) -> None:
        self.market = market
        self._at: dict[date, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {}

    def liquid(self, symbol: str, day: date) -> bool:
        bars = self.market.bars.get(symbol) or {}
        volumes = [bar.quote_volume for k in range(LISTING_VOLUME_DAYS) if (bar := bars.get(day - timedelta(days=k))) is not None]
        return (len(volumes) == LISTING_VOLUME_DAYS and min(volumes) > 0
                and statistics.median(volumes) >= LISTING_VOLUME_FLOOR)

    def at(self, day: date) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        if day not in self._at:
            new, seasoned, unfunded = [], [], []
            for symbol in sorted(self.market.bars):
                first = self.market.first_day(symbol)
                if (symbol == HEDGE or not symbol.endswith("USDT") or not xsb.is_coin(self.market, symbol)
                        or first is None or first > day or not self.liquid(symbol, day)):
                    continue
                age, known = (day - first).days, self.market.funding_day(symbol) is not None
                if age >= LISTING_AGE[1]:
                    if known:
                        seasoned.append(symbol)
                elif age >= LISTING_AGE[0] and first > LISTING_ARCHIVE_START:
                    (new if known else unfunded).append(symbol)
            self._at[day] = (tuple(new), tuple(seasoned), tuple(unfunded))
        return self._at[day]

    def partner(self, symbol: str, seed: str) -> str | None:
        """The seasoned coin a placebo holds in place of ``symbol``: drawn once, from the coins seasoned and liquid at
        the first decision the listing could be held at, so a placebo position lasts as long as a real one."""
        first = self.market.first_day(symbol)
        pool = self.at(_first_decision(first))[1] if first is not None else ()
        return random.Random(f"{seed}:{symbol}").choice(pool) if pool else None


def short_basket(names: Sequence[str]) -> dict[str, float]:
    """Equal shorts, none above :data:`NAME_CAP`, with the same dollars long in the hedge; flat under
    :data:`MIN_SIDE` names. No beta is estimated: a coin in its second week has no history to estimate one from."""
    names = sorted(set(names))
    if len(names) < MIN_SIDE:
        return {}
    weight = min(1 / len(names), NAME_CAP)
    return {**dict.fromkeys(names, -weight), HEDGE: weight * len(names)}


def listing_book(pools: ListingPools, placebo: str | None = None) -> Callable[..., dict[str, float]]:
    """L12: short every coin in its listing window. With ``placebo`` each of those coins is replaced by its seasoned
    partner (held only while the partner itself is liquid that day)."""
    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        new, seasoned, _ = pools.at(day)
        if placebo is None:
            return short_basket(new)
        if len(new) < MIN_SIDE:
            return {}
        usable = set(seasoned)
        return short_basket([p for s in new if (p := pools.partner(s, placebo)) is not None and p in usable])
    return weights


def listing_counts(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """What the listing book would stand on, with no return in it: decisions, names held, events and how many
    eligible coin-decisions have no funding on file. The stop rules are judged here."""
    pools = ListingPools(market)
    days = [d for d in sundays(span) if span[0] - timedelta(days=1) <= d <= span[1]]
    years: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    held_total = unfunded_total = active = 0
    for day in days:
        new, seasoned, unfunded = pools.at(day)
        row = years.setdefault(str(day.year), {"decisions": 0, "active_decisions": 0, "names": [], "events": 0,
                                               "unfunded_coin_decisions": 0, "seasoned": []})
        row["decisions"] += 1
        row["events"] += len(set(new) - seen)
        seen.update(new)
        row["unfunded_coin_decisions"] += len(unfunded)
        row["seasoned"].append(len(seasoned))
        held_total, unfunded_total = held_total + len(new), unfunded_total + len(unfunded)
        if len(new) >= MIN_SIDE:
            row["active_decisions"] += 1
            row["names"].append(len(new))
            active += 1
    for row in years.values():
        names, seasoned = row.pop("names"), row.pop("seasoned")
        row["names_held_median"] = statistics.median(names) if names else 0
        row["seasoned_median"] = statistics.median(seasoned) if seasoned else 0
    firsts = [first for s in market.bars if (first := market.first_day(s)) is not None]
    known = held_total / (held_total + unfunded_total) if held_total + unfunded_total else None
    share = active / len(days) if days else None
    stops = [text for wrong, text in (
        (not firsts or min(firsts) > LISTING_ARCHIVE_START, "the archive does not begin where the definition assumes"),
        (known is None or known < LISTING_MIN_FUNDING_KNOWN, "too many listing-window coins have no funding on file"),
        (share is None or share < LISTING_MIN_ACTIVE_SHARE, "the book is flat at too many decisions"),
        (len(seen) < LISTING_MIN_EVENTS, "too few listings"),
    ) if wrong]
    return {"decisions": len(days), "active_share": None if share is None else round(share, 3), "events": len(seen),
            "funding_known_share": None if known is None else round(known, 3),
            "archive_first_day": min(firsts).isoformat() if firsts else None, "by_year": years,
            "last_day_in_market": lab.last_day(market).isoformat() if firsts else None,
            "stop": stops, "returns_computed": False}


def listing_run(market: xsb.Market, span: tuple[date, date] = SPAN, *, placebos: int = LISTING_PLACEBOS) -> dict[str, Any]:
    """The listing book net of its costs, beside the same book on placebo listings, through rung 2's three
    conditions and rung 3. Refused when the counts say stop."""
    counts = listing_counts(market, span)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    pools = ListingPools(market)
    stressed = functools.partial(simulate_held, unit_of=listing_unit)
    report = measure(market, listing_book(pools), span, simulate=stressed)
    nulls = [measure(market, listing_book(pools, placebo=f"placebo:{k}"), span, simulate=stressed)["annual_sharpe"]
             for k in range(placebos)]
    rungs = {"2a_entry": report["clears_entry"], "2b_later_years": later_years(report["years_total_position_pct"]),
             "2c_beside_placebos": beside_nulls(report["annual_sharpe"], nulls), "3_stability": report["stability"]}
    return {**report, "hypothesis": "H-L1", "logic": "L12", "counts": counts,
            "at_engine_cost_annual_sharpe": measure(market, listing_book(pools), span, simulate=simulate_held)["annual_sharpe"],
            "rungs": rungs,
            "passes": bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"]
                           and rungs["2c_beside_placebos"]["passes"] and rungs["3_stability"]["passes"])}


# --- L13: the lower-tier reversal book (round 9, hypothesis H-R1) -------------------------------------------------

LOWER_TIER_FROM = 100                      # the tier begins after this many ranks of the month's trailing volume
REVERSAL_LOOKBACK = 7                      # days of return the book ranks on
REVERSAL_SKIP = 1                          # days between the last close ranked and the decision day's close
LOWER_NULLS = 300
LOWER_MIN_ACTIVE = 26                      # decisions with a book each of LATER_YEARS needs, or nothing is measured
LOWER_MIN_FUNDING_KNOWN = 0.9              # of the tier's liquid coin-decisions must have funding on file
LOWER_NULL_SEED = 2000                     # the weekly random variables of this null; the sweep's begin at 1000


def skip_day_return(market: xsb.Market, symbol: str, day: date) -> float | None:
    """The :data:`REVERSAL_LOOKBACK`-day return that ends :data:`REVERSAL_SKIP` day before ``day``. A book decided
    on ``day`` trades at the next open, which is the same instant as ``day``'s close; ranking on that close would
    let a last print at the bid or the ask pick the coin and then pay the book as it bounces back."""
    bars = market.bars.get(symbol) or {}
    last = bars.get(day - timedelta(days=REVERSAL_SKIP))
    first = bars.get(day - timedelta(days=REVERSAL_SKIP + REVERSAL_LOOKBACK))
    if last is None or first is None or first.close <= 0:
        return None
    return last.close / first.close - 1


class LowerTier:
    """Per decision day, read from that day and earlier: the coins ranked after the first :data:`LOWER_TIER_FROM`
    by the month's trailing volume that pass the listing book's liquidity floor, split into those with funding on
    file (held) and those without (left out and counted)."""

    def __init__(self, market: xsb.Market, span: tuple[date, date] = SPAN) -> None:
        self.market = market
        self._liquid = ListingPools(market).liquid
        ranked = xsb.universes(market, top_n=len(market.bars),
                               start=date(span[0].year, span[0].month, 1) - timedelta(days=1), end=span[1])
        self.monthly = {date(m.year, m.month, 1): tuple(members[LOWER_TIER_FROM:]) for m, members in ranked.items()}
        self._at: dict[date, tuple[tuple[str, ...], tuple[str, ...]]] = {}

    def at(self, day: date) -> tuple[tuple[str, ...], tuple[str, ...]]:
        if day not in self._at:
            held, unfunded = [], []
            for symbol in self.monthly.get(date(day.year, day.month, 1), ()):
                if symbol == HEDGE or not symbol.endswith("USDT") or not self._liquid(symbol, day):
                    continue
                (held if self.market.funding_day(symbol) is not None else unfunded).append(symbol)
            self._at[day] = (tuple(held), tuple(unfunded))
        return self._at[day]


def lower_book(tier: LowerTier, read: lab.Variable, way: int) -> Callable[..., dict[str, float]]:
    """L1's rank weights on ``read`` over the tier's held coins at the decision; ``way`` below zero is long the low
    values. The members the simulation passes (the top thirty) are not read."""
    inner = book(read, lambda _day: way)

    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        return inner(market, tier.at(day)[0], day, signal, seed=seed)
    return weights


def lower_counts(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """What the lower-tier book would stand on, with no return in it: decisions, how many have enough ranked coins
    for a book, and how many liquid coin-decisions lack funding. The stop rules are judged here."""
    tier = LowerTier(market, span)
    days = [d for d in sundays(span) if span[0] - timedelta(days=1) <= d <= span[1]]
    years: dict[str, dict[str, Any]] = {str(y): {"decisions": 0, "active_decisions": 0, "names": [],
                                                 "unfunded_coin_decisions": 0}
                                        for y in range(span[0].year, span[1].year + 1)}
    held_total = unfunded_total = 0
    first_active: date | None = None
    for day in days:
        row = years.get(str(day.year))
        if row is None:
            continue
        held, unfunded = tier.at(day)
        ranked = sum(1 for s in held if skip_day_return(market, s, day) is not None)
        row["decisions"] += 1
        row["unfunded_coin_decisions"] += len(unfunded)
        held_total, unfunded_total = held_total + len(held), unfunded_total + len(unfunded)
        if ranked >= lab.MIN_NAMES:
            row["active_decisions"] += 1
            row["names"].append(ranked)
            first_active = first_active or day
    for row in years.values():
        names = row.pop("names")
        row["names_ranked_median"] = statistics.median(names) if names else 0
    known = held_total / (held_total + unfunded_total) if held_total + unfunded_total else None
    thin = [str(y) for y in LATER_YEARS if years.get(str(y), {}).get("active_decisions", 0) < LOWER_MIN_ACTIVE]
    stops = [text for wrong, text in (
        (known is None or known < LOWER_MIN_FUNDING_KNOWN, "too many of the tier's coins have no funding on file"),
        (bool(thin), "the tier holds a book at too few decisions in " + ", ".join(thin)),
    ) if wrong]
    return {"decisions": len(days), "active_decisions": sum(r["active_decisions"] for r in years.values()),
            "first_active_decision": first_active.isoformat() if first_active else None,
            "funding_known_share": None if known is None else round(known, 3), "by_year": years,
            "last_day_in_market": lab.last_day(market).isoformat() if market.bars else None,
            "stop": stops, "returns_computed": False}


def lower_run(market: xsb.Market, span: tuple[date, date] = SPAN, *, nulls: int = LOWER_NULLS) -> dict[str, Any]:
    """The lower-tier reversal book net of stressed costs, beside the same book on weekly random variables, through
    rung 2's three conditions and rung 3. A year of the span the book is flat in counts as zero, never as absent.
    Refused when the counts say stop."""
    counts = lower_counts(market, span)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    tier = LowerTier(market, span)
    stressed = functools.partial(simulate_held, unit_of=listing_unit)

    def whole(report: dict[str, Any]) -> dict[str, Any]:
        years = {str(y): report["years_total_position_pct"].get(str(y), 0.0)
                 for y in range(span[0].year, span[1].year + 1)}
        return {**report, "years_total_position_pct": years, "stability": stability(years)}

    report = whole(measure(market, lower_book(tier, skip_day_return, -1), span, simulate=stressed))
    null_sharpes = [measure(market, lower_book(tier, lab._control("week", LOWER_NULL_SEED + k), -1), span,
                            simulate=stressed)["annual_sharpe"] for k in range(nulls)]
    engine = whole(measure(market, lower_book(tier, skip_day_return, -1), span, simulate=simulate_held))
    rungs = {"2a_entry": report["clears_entry"], "2b_later_years": later_years(report["years_total_position_pct"]),
             "2c_beside_nulls": beside_nulls(report["annual_sharpe"], null_sharpes), "3_stability": report["stability"]}
    passes = bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"] and rungs["2c_beside_nulls"]["passes"]
                  and rungs["3_stability"]["passes"])
    lead = not passes and bool(engine["clears_entry"]) and rungs["2c_beside_nulls"]["passes"]
    return {**report, "hypothesis": "H-R1", "logic": "L13", "counts": counts, "rungs": rungs, "passes": passes,
            "at_engine_cost": {k: engine[k] for k in ("annual_sharpe", "total_position_annual_pct", "clears_entry",
                                                      "cost_pct", "years_total_position_pct")},
            "reading": "passes" if passes else "cost_dependent_lead" if lead else "closed"}


# --- L14: the crash-rebound event book (round 10, hypothesis H-C1) -----------------------------------------------

HOURLY_KIND = "klines-1h"
HOUR_MS = 3_600_000
CRASH_WINDOW_HOURS = 4                     # the reference coin's move over these hours makes an event
CRASH_THRESHOLD = -0.05
CRASH_RANK_HOURS = 24                      # coins are ranked on what they did over these hours, net of beta
CRASH_HOLD_HOURS = 72
CRASH_SPACING_HOURS = CRASH_HOLD_HOURS + 1  # the next event is looked for only after the hold: holds never overlap
CRASH_BETA_DAYS = 60
CRASH_SIDE_SHARE = 0.2
CRASH_MIN_RANKED = 20
CRASH_PLACEBOS = 300
CRASH_MIN_EVENTS = 30                      # over the span, or nothing is measured
CRASH_MIN_EVENTS_LATER_YEAR = 3            # in each of LATER_YEARS, or nothing is measured
CRASH_MIN_HOURLY_SHARE = 0.9               # of the universe's coin-events must have hourly bars on file


def hour_of(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()) // 3600


def day_of(hour: int) -> date:
    return datetime.fromtimestamp(hour * 3600, tz=timezone.utc).date()


class Hourly:
    """Hourly opens per symbol as flat arrays of floats (a missing hour is NaN): four hundred coins over five years
    as bar objects do not fit the sandbox. An hour is numbered from the epoch; the open of hour ``h`` is the price
    at that instant."""

    def __init__(self) -> None:
        self.first: dict[str, int] = {}
        self.opens: dict[str, array] = {}

    def put(self, symbol: str, prices: Mapping[int, float]) -> None:
        if prices:
            first, last = min(prices), max(prices)
            self.first[symbol] = first
            self.opens[symbol] = array("d", (prices.get(h, math.nan) for h in range(first, last + 1)))

    def open(self, symbol: str, hour: int) -> float | None:
        series = self.opens.get(symbol)
        if series is None:
            return None
        k = hour - self.first[symbol]
        if k < 0 or k >= len(series) or math.isnan(series[k]):
            return None
        return series[k]

    def last_open(self, symbol: str, after: int, upto: int) -> tuple[int, float] | None:
        """The latest hour in (after, upto] the coin has a bar at, and its open."""
        for hour in range(upto, after, -1):
            price = self.open(symbol, hour)
            if price is not None:
                return hour, price
        return None


def read_hourly(folder: Path, *, before: int | None = None) -> dict[int, float]:
    """``{hour: open}`` from one symbol's monthly 1h zips; nothing at or after hour ``before``."""
    out: dict[int, float] = {}
    for path in sorted(folder.glob("*.zip")) if folder.exists() else []:
        for row in xsb._rows(path):
            try:
                stamp, price = float(row[0]), float(row[1])
            except (ValueError, IndexError):
                continue          # the header row
            if stamp > 1e14:      # microseconds
                stamp /= 1000
            hour = int(stamp // HOUR_MS)
            if price > 0 and (before is None or hour < before):
                out[hour] = price
    return out


def load_hourly(archive: Path, symbols: Iterable[str], span: tuple[date, date] = SPAN) -> Hourly:
    """The symbols' hourly opens, cut at the span's last day: an hour after it is never read."""
    hourly, before = Hourly(), hour_of(span[1] + timedelta(days=1))
    for symbol in sorted(set(symbols)):
        hourly.put(symbol, read_hourly(archive / HOURLY_KIND / symbol, before=before))
    return hourly


def top_hundred(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[date, tuple[str, ...]]:
    tiers = lab.tier_members(market, span)
    return {m: tuple(tiers["top30"][m]) + tuple(tiers["rank31_100"].get(m, ())) for m in tiers["top30"]}


def crash_events(hourly: Hourly, span: tuple[date, date] = SPAN) -> list[int]:
    """Hours at which the reference coin stands :data:`CRASH_THRESHOLD` or more below where it stood
    :data:`CRASH_WINDOW_HOURS` earlier — the first such hour, then none until the hold after it is over, and none
    whose hold would run past the span."""
    out: list[int] = []
    hour = hour_of(span[0]) + max(CRASH_WINDOW_HOURS, CRASH_RANK_HOURS)
    last = hour_of(span[1] + timedelta(days=1)) - 1 - (1 + CRASH_HOLD_HOURS)
    while hour <= last:
        now, then = hourly.open(HEDGE, hour), hourly.open(HEDGE, hour - CRASH_WINDOW_HOURS)
        if now is not None and then is not None and now / then - 1 <= CRASH_THRESHOLD:
            out.append(hour)
            hour += CRASH_SPACING_HOURS
        else:
            hour += 1
    return out


def placebo_times(events: Sequence[int], span: tuple[date, date], hourly: Hourly, seed: str) -> list[int]:
    """As many hours in each year as that year has events, drawn where the reference coin has bars, spaced like
    events among themselves, and clear of every real event's ranking window and hold."""
    rng = random.Random(seed)
    out: list[int] = []
    clear = CRASH_SPACING_HOURS + CRASH_RANK_HOURS
    for year in range(span[0].year, span[1].year + 1):
        wanted = sum(1 for e in events if day_of(e).year == year)
        lo = max(hour_of(date(year, 1, 1)), hour_of(span[0])) + CRASH_RANK_HOURS
        hi = min(hour_of(date(year + 1, 1, 1)), hour_of(span[1] + timedelta(days=1))) - 1 - (1 + CRASH_HOLD_HOURS)
        drawn: list[int] = []
        for _ in range(20_000):
            if len(drawn) == wanted or hi < lo:
                break
            hour = rng.randint(lo, hi)
            if (hourly.open(HEDGE, hour) is None or hourly.open(HEDGE, hour - CRASH_RANK_HOURS) is None
                    or any(abs(hour - e) < clear for e in events)
                    or any(abs(hour - other) < clear for other in out + drawn)):
                continue
            drawn.append(hour)
        out += drawn
    return sorted(out)


def crash_book(market: xsb.Market, hourly: Hourly, members: Sequence[str],
               hour: int) -> tuple[dict[str, float], float] | None:
    """The book decided at ``hour``: every member with hourly bars, funding and a beta is ranked on its move over the
    :data:`CRASH_RANK_HOURS` to ``hour`` less its beta times the reference coin's; the lowest fifth is bought and the
    highest sold, equal sizes, each side one. With it, the reference-coin leg that cancels the book's net beta.
    Nothing after ``hour`` is read except that the coin has a bar at the entry hour."""
    now, then = hourly.open(HEDGE, hour), hourly.open(HEDGE, hour - CRASH_RANK_HOURS)
    if now is None or then is None:
        return None
    move, day = now / then - 1, day_of(hour) - timedelta(days=1)
    residual: dict[str, float] = {}
    betas: dict[str, float] = {}
    for symbol in members:
        if symbol == HEDGE or market.funding_day(symbol) is None or hourly.open(symbol, hour + 1) is None:
            continue
        here, before = hourly.open(symbol, hour), hourly.open(symbol, hour - CRASH_RANK_HOURS)
        beta = bs._beta(market, symbol, day, CRASH_BETA_DAYS) if here is not None and before is not None else None
        if beta is None:
            continue
        residual[symbol], betas[symbol] = here / before - 1 - beta * move, beta
    if len(residual) < CRASH_MIN_RANKED:
        return None
    order = sorted(residual, key=lambda s: (residual[s], s))
    side = max(MIN_SIDE, int(len(order) * CRASH_SIDE_SHARE))
    weights = {**{s: 1 / side for s in order[:side]}, **{s: -1 / side for s in order[-side:]}}
    return weights, -sum(w * betas[s] for s, w in weights.items())


class _FundingIndex:
    """Settlement times and running sums per symbol, so a hold's funding is two lookups."""

    def __init__(self, market: xsb.Market) -> None:
        self.market = market
        self._rows: dict[str, tuple[list[int], list[float]]] = {}

    def between(self, symbol: str, after_ms: int, upto_ms: int) -> float:
        if symbol not in self._rows:
            rows = self.market.funding.get(symbol) or []
            total, sums = 0.0, [0.0]
            for _, rate in rows:
                total += rate
                sums.append(total)
            self._rows[symbol] = ([ms for ms, _ in rows], sums)
        times, sums = self._rows[symbol]
        return sums[bisect.bisect_right(times, upto_ms)] - sums[bisect.bisect_right(times, after_ms)]


def crash_event(hourly: Hourly, funding: _FundingIndex, weights: Mapping[str, float], hedge: float, hour: int,
                *, unit_of: Callable[[str], float] = None) -> dict[str, float] | None:
    """One event's result per unit of one side: in at the open of the hour after ``hour`` — an hour after the print
    that ranked the coins — and out :data:`CRASH_HOLD_HOURS` later. A coin whose bars stop inside the hold leaves at
    its last open and its loss is counted; it is never dropped. Cost is paid on the way in and on the way out."""
    unit_of = unit_of or listing_unit
    enter, leave = hour + 1, hour + 1 + CRASH_HOLD_HOURS
    legs = dict(weights)
    if hedge:
        legs[HEDGE] = legs.get(HEDGE, 0.0) + hedge
    gross = cost = paid = 0.0
    for symbol, weight in legs.items():
        entry = hourly.open(symbol, enter)
        if entry is None:
            if symbol == HEDGE:
                return None
            continue
        out = hourly.last_open(symbol, enter, leave) or (enter, entry)
        gross += weight * (out[1] / entry - 1)
        cost += abs(weight) * unit_of(symbol) * 2
        paid += -weight * funding.between(symbol, enter * HOUR_MS, out[0] * HOUR_MS)
    return {"gross": gross, "cost": cost, "funding": paid, "net": gross - cost + paid}


def crash_daily(market: xsb.Market, hourly: Hourly, monthly: Mapping[date, Sequence[str]], times: Sequence[int],
                *, hedged: bool = True) -> dict[date, dict[str, float]]:
    """Each event's result on the day its hold ends."""
    funding, daily = _FundingIndex(market), {}
    for hour in times:
        day = day_of(hour)
        built = crash_book(market, hourly, monthly.get(date(day.year, day.month, 1), ()), hour)
        result = crash_event(hourly, funding, built[0], built[1] if hedged else 0.0, hour) if built else None
        if result is None:
            continue
        row = daily.setdefault(day_of(hour + 1 + CRASH_HOLD_HOURS), {"gross": 0.0, "cost": 0.0, "funding": 0.0, "net": 0.0})
        for key, value in result.items():
            row[key] += value
    return daily


def crash_counts(market: xsb.Market | None, hourly: Hourly, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """What the crash book would stand on, with no return of the book in it. With ``market`` None only the events
    are counted (the reference coin's bars are enough for that); with it, also how much of the universe has hourly
    bars at each event and how many events a book stands at. The stop rules are judged here."""
    events = crash_events(hourly, span)
    years = {str(y): {"events": 0} for y in range(span[0].year, span[1].year + 1)}
    for hour in events:
        years[str(day_of(hour).year)]["events"] += 1
    standing, share = events, None
    if market is not None:
        monthly = top_hundred(market, span)
        asked = found = 0
        standing = []
        for row in years.values():
            row.update({"events_with_a_book": 0, "ranked": []})
        for hour in events:
            day = day_of(hour)
            members = [s for s in monthly.get(date(day.year, day.month, 1), ()) if s != HEDGE]
            asked, found = asked + len(members), found + sum(1 for s in members if hourly.open(s, hour) is not None)
            built = crash_book(market, hourly, members, hour)
            if built is not None:
                standing.append(hour)
                years[str(day.year)]["events_with_a_book"] += 1
                years[str(day.year)]["ranked"].append(len(built[0]))
        for row in years.values():
            ranked = row.pop("ranked")
            row["positions_median"] = statistics.median(ranked) if ranked else 0
        share = found / asked if asked else None
    per_year = {str(y): sum(1 for h in standing if day_of(h).year == y) for y in LATER_YEARS}
    thin = [y for y, n in per_year.items() if n < CRASH_MIN_EVENTS_LATER_YEAR]
    stops = [text for wrong, text in (
        (len(standing) < CRASH_MIN_EVENTS, "too few events over the span"),
        (bool(thin), "too few events in " + ", ".join(thin)),
        (market is not None and (share is None or share < CRASH_MIN_HOURLY_SHARE),
         "too many of the universe's coins have no hourly bars at the events"),
    ) if wrong]
    return {"events": len(events), "events_with_a_book": len(standing) if market is not None else None,
            "by_year": years, "hourly_share": None if share is None else round(share, 3),
            "event_hours": [datetime.fromtimestamp(h * 3600, tz=timezone.utc).strftime("%Y-%m-%dT%H:00Z") for h in events],
            "reference_only": market is None, "stop": stops, "returns_computed": False}


def crash_run(market: xsb.Market, hourly: Hourly, span: tuple[date, date] = SPAN,
              *, placebos: int = CRASH_PLACEBOS) -> dict[str, Any]:
    """The crash book net of stressed costs and funding, with its beta leg, beside the same book at placebo hours,
    through rung 2's three conditions and rung 3. A month or a year with no event counts as zero. Refused when the
    counts say stop."""
    counts = crash_counts(market, hourly, span)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    monthly, events = top_hundred(market, span), crash_events(hourly, span)

    def read(times: Sequence[int], *, hedged: bool = True) -> dict[str, Any]:
        daily = crash_daily(market, hourly, monthly, times, hedged=hedged)
        report = measure(market, None, span, simulate=lambda *_a, **_k: {"daily": daily})
        years = {str(y): report["years_total_position_pct"].get(str(y), 0.0)
                 for y in range(span[0].year, span[1].year + 1)}
        return {**report, "years_total_position_pct": years, "stability": stability(years)}

    report, bare = read(events), read(events, hedged=False)
    nulls = [read(placebo_times(events, span, hourly, f"crash-placebo:{k}"))["annual_sharpe"] for k in range(placebos)]
    after = [out[1] / entry - 1 for h in events
             if (entry := hourly.open(HEDGE, h + 1)) is not None
             and (out := hourly.last_open(HEDGE, h + 1, h + 1 + CRASH_HOLD_HOURS)) is not None]
    rungs = {"2a_entry": report["clears_entry"], "2b_later_years": later_years(report["years_total_position_pct"]),
             "2c_beside_placebos": beside_nulls(report["annual_sharpe"], nulls), "3_stability": report["stability"]}
    return {**report, "hypothesis": "H-C1", "logic": "L14", "counts": counts, "rungs": rungs,
            "passes": bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"]
                           and rungs["2c_beside_placebos"]["passes"] and rungs["3_stability"]["passes"]),
            "without_the_beta_leg": {k: bare[k] for k in ("annual_sharpe", "total_position_annual_pct",
                                                          "years_total_position_pct")},
            "reference_after_events": {"events": len(after), "mean_pct": round(statistics.fmean(after) * 100, 2) if after else None,
                                       "positive": sum(1 for v in after if v > 0)}}


# --- the round ---------------------------------------------------------------------------------------------------

# --- L15: the deep-negative-funding book (round 11, hypothesis H-F1) -----------------------------------------------

DEEP_FUNDING = -0.005                      # a coin whose last DEEP_WINDOW days of funding sum to this or less is held
DEEP_WINDOW = 7
DEEP_NAME_CAP = 0.20                       # of the long side: five names fill the book, fewer leave part of it idle
DEEP_BETA_DAYS = 60
DEEP_NEIGHBOURS = 10                       # the matched placebo draws among this many coins nearest in trailing return
DEEP_PLACEBOS = 300
DEEP_MIN_ACTIVE = 26                       # decisions with a position each of LATER_YEARS needs, or nothing is measured
DEEP_MIN_FUNDING_KNOWN = 0.9               # of the pool's coin-decisions must have funding on file
DEEP_CARRY_SHARE = 0.5                     # of a passing book's return before costs the alts' funding must be: else price carried it
HOT_FUNDING = 0.01                         # L17 (round 14): a coin whose last DEEP_WINDOW days of funding sum to this or more is sold
GAP_DISCOUNT = -0.00075                    # L18: the perp's close under its own spot's, averaged over DEEP_WINDOW days.
#                                            The funding formula turns a standing premium of this size into DEEP_FUNDING a week
GAP_MIN_DAYS = 5                           # of the DEEP_WINDOW days must have both closes, or the coin is out of L18's pool


class DeepFunding:
    """Per decision day, read from that day and earlier: the pool (coin perps listed :data:`xsb.MIN_AGE_DAYS` or
    more, over the listing book's liquidity floor, with funding settled in the window and a beta), each with its
    trailing funding, beta and trailing return; and how many otherwise eligible coins have no funding on file."""

    def __init__(self, market: xsb.Market, threshold: float = DEEP_FUNDING) -> None:
        self.market = market
        self.threshold = threshold
        self.side = 1 if threshold < 0 else -1      # a coin paid to hold is bought; one that pays its holders is sold
        self._liquid = ListingPools(market).liquid
        self._at: dict[date, tuple[dict[str, tuple[float, float, float | None]], int]] = {}
        self._picks: dict[date, tuple[str, ...]] = {}
        self._start: dict[tuple[str, date], date] = {}
        self._others: dict[tuple[str, date, bool], tuple[str, ...]] = {}

    def at(self, day: date) -> tuple[dict[str, tuple[float, float, float | None]], int]:
        if day not in self._at:
            pool: dict[str, tuple[float, float, float | None]] = {}
            unfunded = 0
            for symbol in sorted(self.market.bars):
                first = self.market.first_day(symbol)
                if (symbol == HEDGE or not symbol.endswith("USDT") or not xsb.is_coin(self.market, symbol)
                        or first is None or first > day - timedelta(days=xsb.MIN_AGE_DAYS)
                        or not self._liquid(symbol, day)):
                    continue
                if self.market.funding_day(symbol) is None:
                    unfunded += 1
                    continue
                paid = self.reading(symbol, day)
                beta = bs._beta(self.market, symbol, day, DEEP_BETA_DAYS)
                if paid is not None and beta is not None:
                    pool[symbol] = (paid, beta, xsb.trailing_return(self.market, symbol, day, DEEP_WINDOW))
            self._at[day] = (pool, unfunded)
        return self._at[day]

    def reading(self, symbol: str, day: date) -> float | None:
        """What a coin is picked on: the funding settled over the window."""
        return xsb.trailing_funding(self.market, symbol, day, DEEP_WINDOW)

    def deep(self, value: float) -> bool:
        """Past the threshold, on the threshold's own side of zero."""
        return value <= self.threshold if self.threshold < 0 else value >= self.threshold

    def picks(self, day: date) -> tuple[str, ...]:
        if day not in self._picks:
            self._picks[day] = tuple(s for s, (paid, _, _) in self.at(day)[0].items() if self.deep(paid))
        return self._picks[day]

    def spell_start(self, symbol: str, day: date) -> date:
        """The first of the unbroken run of weekly decisions, ending at ``day``, at which ``symbol`` was a pick."""
        key = (symbol, day)
        if key not in self._start:
            before = day - timedelta(days=7)
            self._start[key] = self.spell_start(symbol, before) if symbol in self.picks(before) else day
        return self._start[key]

    def partner(self, symbol: str, day: date, seed: str, *, matched: bool) -> str | None:
        """The coin a placebo holds in place of ``symbol``: drawn once, at the first decision of the spell, from the
        pool's coins that are not picks that day, so a placebo position lasts as long as the real one. ``matched``
        draws among the :data:`DEEP_NEIGHBOURS` nearest to ``symbol`` in trailing return: a coin as beaten down,
        without the funding."""
        start = self.spell_start(symbol, day)
        key = (symbol, start, matched)
        if key not in self._others:
            pool = self.at(start)[0]
            others = sorted(s for s, (paid, _, _) in pool.items() if not self.deep(paid))
            own = pool[symbol][2] if symbol in pool else None
            if matched and own is not None:
                near = sorted((s for s in others if pool[s][2] is not None), key=lambda s: (abs(pool[s][2] - own), s))
                others = near[:DEEP_NEIGHBOURS] or others
            self._others[key] = tuple(others)
        others = self._others[key]
        return random.Random(f"{seed}:{symbol}:{start.isoformat()}").choice(others) if others else None


def deep_basket(names: Iterable[str], betas: Mapping[str, float], *, hedged: bool = True, side: int = 1) -> dict[str, float]:
    """Equal longs (``side`` -1: equal shorts), none above :data:`DEEP_NAME_CAP`, and the hedge coin against their
    summed beta. Under five names the rest of that side is idle and earns nothing."""
    names = sorted(set(names))
    if not names:
        return {}
    weight = side * min(1 / len(names), DEEP_NAME_CAP)
    out = dict.fromkeys(names, weight)
    hedge = -sum(weight * betas[s] for s in names)
    if hedged and hedge:
        out[HEDGE] = hedge
    return out


def deep_book(pools: DeepFunding, placebo: str | None = None, *, matched: bool = False,
              hedged: bool = True) -> Callable[..., dict[str, float]]:
    """L15: long every pool coin whose trailing funding is deep negative (L17, a pool with a positive threshold:
    short every coin whose funding is deep positive). With ``placebo`` each of those coins is replaced by its
    partner (held only while the partner itself is in the pool that day)."""
    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        pool = pools.at(day)[0]
        names = pools.picks(day)
        if placebo is not None:
            names = [p for s in names if (p := pools.partner(s, day, placebo, matched=matched)) is not None and p in pool]
        return deep_basket(names, {s: pool[s][1] for s in names}, hedged=hedged, side=pools.side)
    return weights


def _median(values: Sequence[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return round(statistics.median(kept), 4) if kept else None


def deep_counts(market: xsb.Market, span: tuple[date, date] = SPAN, *, pools: DeepFunding | None = None) -> dict[str, Any]:
    """What the deep-funding book would stand on, with nothing earned after a decision in it: decisions, names,
    spells, the picks' trailing funding (the signal), and how beaten down and how volatile the picks are beside the
    rest of the pool. The stop rules are judged here."""
    pools = pools or DeepFunding(market)
    days = [d for d in sundays(span) if span[0] - timedelta(days=1) <= d <= span[1]]
    years: dict[str, dict[str, Any]] = {str(y): {"decisions": 0, "active_decisions": 0, "names": [], "invested": [],
                                                 "spells": 0, "pool": [], "unfunded_coin_decisions": 0, "paid": [],
                                                 "picked": []}
                                        for y in range(span[0].year, span[1].year + 1)}
    pooled = unfunded_total = 0
    lengths: list[int] = []
    running: dict[str, int] = {}
    traits: dict[str, list[float | None]] = {"picks_back": [], "pool_back": [], "picks_vol": [], "pool_vol": []}
    for day in days:
        row = years.get(str(day.year))
        if row is None:
            continue
        pool, unfunded = pools.at(day)
        picks = pools.picks(day)
        row["decisions"] += 1
        row["pool"].append(len(pool))
        row["unfunded_coin_decisions"] += unfunded
        row["invested"].append(min(1.0, len(picks) * DEEP_NAME_CAP))
        if pool:
            row["picked"].append(len(picks) / len(pool))
        pooled, unfunded_total = pooled + len(pool), unfunded_total + unfunded
        for symbol in list(running):
            if symbol not in picks:
                lengths.append(running.pop(symbol))
        for symbol in picks:
            if symbol not in running:
                row["spells"] += 1
            running[symbol] = running.get(symbol, 0) + 1
            row["paid"].append(pool[symbol][0])
        if picks:
            row["active_decisions"] += 1
            row["names"].append(len(picks))
        for symbol, (_, _, back) in pool.items():
            side = "picks" if symbol in picks else "pool"
            traits[f"{side}_back"].append(back)
            traits[f"{side}_vol"].append(bs._vol(market, symbol, day, lab.LOOKBACK))
    lengths.extend(running.values())
    for row in years.values():
        names, invested, pool_sizes, paid = row.pop("names"), row.pop("invested"), row.pop("pool"), row.pop("paid")
        row["names_held_median"] = statistics.median(names) if names else 0
        row["invested_share_mean"] = round(statistics.fmean(invested), 3) if invested else 0.0
        row["pool_median"] = statistics.median(pool_sizes) if pool_sizes else 0
        row["picks_trailing_funding_mean"] = round(statistics.fmean(paid), 5) if paid else None
        picked = row.pop("picked")
        row["picked_share_of_pool_mean"] = round(statistics.fmean(picked), 3) if picked else None
    known = pooled / (pooled + unfunded_total) if pooled + unfunded_total else None
    thin = [str(y) for y in LATER_YEARS if years.get(str(y), {}).get("active_decisions", 0) < DEEP_MIN_ACTIVE]
    stops = [text for wrong, text in (
        (known is None or known < DEEP_MIN_FUNDING_KNOWN, "too many of the pool's coins have no funding on file"),
        (bool(thin), "the book holds a position at too few decisions in " + ", ".join(thin)),
    ) if wrong]
    return {"decisions": len(days), "active_decisions": sum(r["active_decisions"] for r in years.values()),
            "spells": len(lengths), "spell_weeks_median": statistics.median(lengths) if lengths else 0,
            "funding_known_share": None if known is None else round(known, 3), "by_year": years,
            "beside_the_pool": {"trailing_move_median": {"picks": _median(traits["picks_back"]), "pool": _median(traits["pool_back"])},
                                "volatility_median": {"picks": _median(traits["picks_vol"]), "pool": _median(traits["pool_vol"])}},
            "last_day_in_market": lab.last_day(market).isoformat() if market.bars else None,
            "stop": stops, "returns_computed": False}


def _before_costs(report: Mapping[str, Any]) -> float:
    return report["sum_pct"] + report["cost_pct"] - report["funding_pct"]


def deep_legs(report: Mapping[str, Any], bare: Mapping[str, Any]) -> dict[str, dict[str, float]]:
    """The book split into its alts and its hedge. The held accounting adds price, funding and cost coin by coin, so
    the hedge is exactly the book less the same alts held without it."""
    return {"alts": {"price_pct": round(_before_costs(bare), 2), "funding_pct": bare["funding_pct"], "cost_pct": bare["cost_pct"]},
            "hedge": {"price_pct": round(_before_costs(report) - _before_costs(bare), 2),
                      "funding_pct": round(report["funding_pct"] - bare["funding_pct"], 2),
                      "cost_pct": round(report["cost_pct"] - bare["cost_pct"], 2)}}


def deep_run(market: xsb.Market, span: tuple[date, date] = SPAN, *, placebos: int = DEEP_PLACEBOS,
             pools: DeepFunding | None = None, names: tuple[str, str, str] = ("H-F1", "L15", "not_apart_from_beaten_down_coins"),
             counter: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    """The deep-funding book net of stressed costs, beside the same book on placebo coins and on placebo coins as
    beaten down, through rung 2's three conditions and rung 3. A year the book is flat in counts as zero. Refused
    when the counts say stop. ``pools`` is the book's pool (L15's by default), ``names`` its hypothesis, logic and
    what a book not apart from the matched placebos is called, ``counter`` the counts whose stop rules refuse it."""
    pools = pools or DeepFunding(market)
    counts = counter(market, span) if counter else deep_counts(market, span, pools=pools)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    stressed = functools.partial(simulate_held, unit_of=listing_unit)

    def whole(report: dict[str, Any]) -> dict[str, Any]:
        years = {str(y): report["years_total_position_pct"].get(str(y), 0.0)
                 for y in range(span[0].year, span[1].year + 1)}
        return {**report, "years_total_position_pct": years, "stability": stability(years)}

    report = whole(measure(market, deep_book(pools), span, simulate=stressed))
    bare = whole(measure(market, deep_book(pools, hedged=False), span, simulate=stressed))
    side = ("annual_sharpe", "total_position_annual_pct")
    plain_rows = [tuple(r[k] for k in side) for r in
                  (measure(market, deep_book(pools, placebo=f"plain:{k}"), span, simulate=stressed) for k in range(placebos))]
    alike_rows = [tuple(r[k] for k in side) for r in
                  (measure(market, deep_book(pools, placebo=f"matched:{k}", matched=True), span, simulate=stressed)
                   for k in range(placebos))]
    plain, alike = [row[0] for row in plain_rows], [row[0] for row in alike_rows]

    def net_mean(rows: Sequence[tuple[float | None, float | None]]) -> float | None:
        kept = [row[1] for row in rows if row[1] is not None]
        return round(statistics.fmean(kept), 2) if kept else None

    legs = deep_legs(report, bare)
    rungs = {"2a_entry": report["clears_entry"], "2b_later_years": later_years(report["years_total_position_pct"]),
             "2c_beside_placebos": beside_nulls(report["annual_sharpe"], plain), "3_stability": report["stability"]}
    matched = beside_nulls(report["annual_sharpe"], alike)
    ladder = bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"] and rungs["2c_beside_placebos"]["passes"]
                  and rungs["3_stability"]["passes"])
    earned = _before_costs(report) + report["funding_pct"]
    carried = earned > 0 and legs["alts"]["funding_pct"] >= DEEP_CARRY_SHARE * earned
    reading = ("closed" if not ladder else names[2] if not matched["passes"]
               else "passes_on_carry" if carried else "passes_on_price")
    return {**report, "hypothesis": names[0], "logic": names[1], "counts": counts, "rungs": rungs,
            "beside_matched_placebos": matched, "legs": legs,
            # what the same book earns on coins the signal did not pick: the part of the result that is the book's
            # structure (which side of the alts, against which side of the hedge), not the signal
            "placebo_net_total_position_annual_pct_mean": {"plain": net_mean(plain_rows), "matched": net_mean(alike_rows)},
            "without_the_hedge": {k: bare[k] for k in ("annual_sharpe", "total_position_annual_pct", "years_total_position_pct")},
            "at_engine_cost_annual_sharpe": measure(market, deep_book(pools), span, simulate=simulate_held)["annual_sharpe"],
            "passes": ladder and matched["passes"], "reading": reading}


# --- L17: the deep-positive-funding book (round 14, hypothesis H-F2) ---------------------------------------------------

HOT_NAMES = ("H-F2", "L17", "not_apart_from_run_up_coins")


def hot_counts(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    return deep_counts(market, span, pools=DeepFunding(market, HOT_FUNDING))


def hot_run(market: xsb.Market, span: tuple[date, date] = SPAN, *, placebos: int = DEEP_PLACEBOS) -> dict[str, Any]:
    """L15 mirrored: every pool coin whose funding is deep positive sold in equal weights, the hedge coin bought
    against their summed beta, beside the same book on other coins and on coins that ran up as much."""
    return deep_run(market, span, placebos=placebos, pools=DeepFunding(market, HOT_FUNDING), names=HOT_NAMES)


# --- L18: the spot-gap book (round 14, hypothesis H-G1) ------------------------------------------------------------------

GAP_NAMES = ("H-G1", "L18", "not_apart_from_beaten_down_coins")


class GapPools(DeepFunding):
    """L15's pool and book, picked on how far the perp closed under its own spot instead of on the funding. A coin
    with no spot pair, or with both closes (within the spot-share search's price band of each other) on fewer than
    :data:`GAP_MIN_DAYS` of the window's days, is out of the pool. The market must carry the spot bars
    (:func:`with_spot`)."""

    def __init__(self, market: xsb.Market) -> None:
        super().__init__(market, GAP_DISCOUNT)

    def reading(self, symbol: str, day: date) -> float | None:
        pair = (getattr(self.market, "spot_of", None) or {}).get(symbol)
        if pair is None:
            return None
        spot, perp = self.market.spot.get(pair[0]) or {}, self.market.bars[symbol]
        gaps = [gap for k in range(DEEP_WINDOW)
                if (p := perp.get(day - timedelta(days=k))) is not None
                and (b := spot.get(day - timedelta(days=k))) is not None and b.close > 0
                # a pair whose prices are this far apart is another asset under the same name (the spot-share
                # search's guard): without it one mismatched pair is a pick every week and never one of L15's
                and abs(gap := p.close / (b.close * pair[1]) - 1) <= lab.sp.PRICE_BAND]
        return statistics.fmean(gaps) if len(gaps) >= GAP_MIN_DAYS else None


def gap_overlap(market: xsb.Market, span: tuple[date, date] = SPAN, *, pools: GapPools | None = None) -> dict[str, Any]:
    """How much of the gap book is L15 under another signal: of its coin-decisions, the share that are L15's picks
    the same day (and, beside it, L17's). No return is read. The limit and the decisions it needs are the ones the
    spot-share search judged its own overlap by."""
    gaps, cold, hot = pools or GapPools(market), DeepFunding(market), DeepFunding(market, HOT_FUNDING)
    picked = shared = hot_shared = decisions = chance_n = chance_d = pool_gap = pool_cold = 0
    for day in (d for d in sundays(span) if span[0] - timedelta(days=1) <= d <= span[1]):
        pool, mine, theirs = gaps.at(day)[0], set(gaps.picks(day)), set(cold.picks(day))
        pool_gap, pool_cold = pool_gap + len(pool), pool_cold + len(cold.at(day)[0])
        chance_n, chance_d = chance_n + len(theirs & set(pool)), chance_d + len(pool)
        if mine:
            decisions += 1
            picked, shared, hot_shared = picked + len(mine), shared + len(mine & theirs), hot_shared + len(mine & set(hot.picks(day)))
    share = round(shared / picked, 3) if picked else None
    enough = decisions >= lab.sp.MIN_COMPARED
    return {"reference": "L15", "decisions_compared": decisions, "minimum_compared": lab.sp.MIN_COMPARED,
            "coin_decisions": picked, "limit": lab.sp.OVERLAP_LIMIT,
            "share_that_are_l15_picks": share,
            "share_that_are_l17_picks": round(hot_shared / picked, 3) if picked else None,
            "chance_level": round(chance_n / chance_d, 3) if chance_d else None,
            "pool_beside_l15s_pool": round(pool_gap / pool_cold, 3) if pool_cold else None,
            "independent": bool(share < lab.sp.OVERLAP_LIMIT) if enough and share is not None else None}


def gap_counts(market: xsb.Market, span: tuple[date, date] = SPAN, *, pools: GapPools | None = None) -> dict[str, Any]:
    """L15's counts on the gap pool, with the overlap rule among the stop rules."""
    pools = pools or GapPools(market)
    counts = deep_counts(market, span, pools=pools)
    for row in counts["by_year"].values():
        row["picks_gap_mean"] = row.pop("picks_trailing_funding_mean")      # the signal here is the gap
    overlap = gap_overlap(market, span, pools=pools)
    stops = list(counts["stop"])
    if overlap["independent"] is None:
        stops.append("too few decisions with a gap pick to tell the book from L15")
    elif not overlap["independent"]:
        stops.append("the gap picks are L15's picks: H-F1 under another signal, not a reading of its own")
    return {**counts, "overlap": overlap, "stop": stops}


def gap_run(market: xsb.Market, span: tuple[date, date] = SPAN, *, placebos: int = DEEP_PLACEBOS) -> dict[str, Any]:
    pools = GapPools(market)
    return deep_run(market, span, placebos=placebos, pools=pools, names=GAP_NAMES,
                    counter=functools.partial(gap_counts, pools=pools))


def with_spot(cache: Path, market: xsb.Market, span: tuple[date, date] = SPAN) -> xsb.Market | None:
    """``market`` with the spot bars and each perp's pair hung on it, cut at the span's end; None without a listing."""
    try:
        listing = set(json.loads((cache / lab.sp.SPOT_DIR / lab.ba.SYMBOLS_FILENAME).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        listing = set()
    if not listing:
        return None
    return lab.sp.attach(market, xsb.load_market(cache / lab.sp.SPOT_DIR, funding=False), listing, span[1])


# --- L20: the funding tail held with its own spot (round 16, hypothesis H-B1) --------------------------------------------

BASIS_TAIL = 10                            # the pool's top one in this many by trailing funding is the tail
BASIS_NOT_A_TAIL = 0.25                    # held share of the pool, on average, at or over this: the result is labelled so
BASIS_PLACEBOS = 300
BASIS_MIN_ACTIVE = DEEP_MIN_ACTIVE
BASIS_SPOT_FEE_BPS = lab.sp.fb.fb.SPOT_FEE_BPS       # FUNDING_BASIS_V0.1's spot taker fee
BASIS_LIQUIDATION = lab.sp.fb.fb.LIQUIDATION_RATIO   # FUNDING_BASIS_V0.1: a 1x short is liquidated near twice its entry
BASIS_NAMES = ("H-B1", "L20")


def paid_over_the_middle(pool: Mapping[str, float]) -> set[str]:
    """The pool's coins whose trailing funding is strictly above the pool's median and above zero. Strictly: much of
    a pool can sit at one default rate, and a coin at the median is the typical coin, not one that is paid more."""
    if not pool:
        return set()
    middle = statistics.median(pool.values())
    return {s for s, value in pool.items() if value > middle and value > 0}


def tail_of(pool: Mapping[str, float]) -> tuple[tuple[str, ...], bool]:
    """The tail of a pool's trailing funding, and whether a tie at the tenth's edge was left out. The tail is the
    top one in :data:`BASIS_TAIL` (rounded up), each strictly above the pool's median and above zero. Coins tied
    with the best value outside the tenth are left out whole: name order never decides a pick."""
    if not pool:
        return (), False
    ranked = sorted(pool.items(), key=lambda item: (-item[1], item[0]))
    count = math.ceil(len(ranked) / BASIS_TAIL)
    edge = ranked[count][1] if count < len(ranked) else None
    top = [s for s, value in ranked[:count] if edge is None or value > edge]
    return tuple(sorted(set(top) & paid_over_the_middle(pool))), len(top) < count


class BasisTail:
    """The funding tail, held as pairs, decision by decision over a span. Pool: L15's pool among the coins L18's
    pool admits (a spot pair whose close sat beside the perp's on enough of the window's days), read on L15's
    trailing funding. A coin enters when it is in :func:`tail_of` the pool and stays while its funding is strictly
    above the pool's median and above zero. What is held depends on what was held the week before, so the held sets
    are built once, in order, from the span's first decision."""

    def __init__(self, market: xsb.Market, span: tuple[date, date] = SPAN) -> None:
        self.market = market
        self._funding, self._paired = DeepFunding(market), GapPools(market)
        self.days = [d for d in sundays(span) if span[0] - timedelta(days=1) <= d <= span[1]]
        self._pool: dict[date, dict[str, float]] = {}
        self._held: dict[date, tuple[str, ...]] = {}
        self._tail: dict[date, tuple[str, ...]] = {}
        self._start: dict[tuple[str, date], date] = {}
        self.tied: set[date] = set()                   # decisions at which a tie at the tenth's edge was left out
        before: tuple[str, ...] = ()
        last: date | None = None
        for day in self.days:
            pool = self.pool(day)
            tail, tied = tail_of(pool)
            if tied:
                self.tied.add(day)
            held = tuple(sorted((set(before) & paid_over_the_middle(pool)) | set(tail)))
            for symbol in held:
                self._start[(symbol, day)] = self._start[(symbol, last)] if last is not None and symbol in before else day
            self._tail[day], self._held[day] = tail, held
            before, last = held, day

    def pool(self, day: date) -> dict[str, float]:
        if day not in self._pool:
            paired = self._paired.at(day)[0]
            self._pool[day] = {s: row[0] for s, row in self._funding.at(day)[0].items() if s in paired}
        return self._pool[day]

    def unfunded(self, day: date) -> int:
        return self._funding.at(day)[1]

    def l15_pool(self, day: date) -> int:
        return len(self._funding.at(day)[0])

    def tail(self, day: date) -> tuple[str, ...]:
        return self._tail.get(day, ())

    def held(self, day: date) -> tuple[str, ...]:
        return self._held.get(day, ())

    def spell_start(self, symbol: str, day: date) -> date:
        return self._start[(symbol, day)]

    def partner(self, symbol: str, day: date, seed: str) -> str | None:
        """The coin a placebo holds in place of ``symbol``: drawn once, at the spell's first decision, from the pool
        coins the book did not hold that day, so a placebo pair lasts as long as the real one."""
        start = self.spell_start(symbol, day)
        mine = set(self.held(start))
        others = sorted(s for s in self.pool(start) if s not in mine)
        return random.Random(f"{seed}:{symbol}:{start.isoformat()}").choice(others) if others else None


def pair_basket(names: Iterable[str]) -> dict[str, float]:
    """Equal pairs, none above :data:`DEEP_NAME_CAP` of a side. A weight ``w`` is ``w`` of the coin's spot bought and
    ``w`` of its perp sold; under five names the rest of the book is idle."""
    names = sorted(set(names))
    return dict.fromkeys(names, min(1 / len(names), DEEP_NAME_CAP)) if names else {}


def basis_book(tail: BasisTail, placebo: str | None = None) -> Callable[..., dict[str, float]]:
    """L20: a pair on every coin the tail holds. With ``placebo`` each of those coins is replaced by its partner
    (held only while the partner itself is in the pool that day)."""
    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        names: Iterable[str] = tail.held(day)
        if placebo is not None:
            pool = tail.pool(day)
            names = [p for s in names if (p := tail.partner(s, day, placebo)) is not None and p in pool]
        return pair_basket(names)
    return weights


def pair_unit(*, spot: bool, stressed: bool = True) -> float:
    """Cost per unit traded on one leg of a pair: the leg's taker fee and the stressed slippage (``stressed`` False:
    the engine's). The stressed value was measured on perps; no spot value is on file."""
    fee = BASIS_SPOT_FEE_BPS if spot else xsb.cost.DEFAULT_TAKER_FEE_BPS
    slippage = LISTING_SLIPPAGE_BPS if stressed else xsb.cost.DEFAULT_SLIPPAGE_BPS
    return (fee + slippage) / 10_000


def simulate_pairs(market: xsb.Market, signal: str, monthly: Mapping[date, Sequence[str]], *, start: date, end: date,
                   weigher: Callable[..., dict[str, float]], stressed: bool = True,
                   log: dict[str, list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    """Daily net returns of a book of pairs: the held accounting (:func:`simulate_held`) on two legs a coin.

    A weight ``w`` holds ``w`` of the coin's spot and is short ``w`` of its perp, both from the entry day's open. The
    quantities are fixed until the next weekly decision, where both legs are marked again and the trade is the
    difference between the target and what each leg has become (this re-mark stands where FUNDING_BASIS_V0.1 reset a
    pair at 1.5 times its entry). Funding is received on what the short is worth that day. A pair ends, with cost on
    what is sold, in three ways, each written to ``log``:

    - **liquidated**: the perp's high (its last price; no mark series is read) reaches :data:`BASIS_LIQUIDATION`
      times the open it was last marked at. The margin left is lost, the spot is sold at that day's close, and the
      day pays no funding (FUNDING_BASIS_V0.1's rule).
    - **out of band**: the two closes are further apart than the spot-share search's price band, so the pair may be
      two assets under one name. Both legs close at that day's close. A gain printed that day is not counted, a loss
      is, and the day pays no funding: a spliced series cannot carry a result.
    - **a leg ends**: the spot or the perp has no bar the next day. Both legs close at that day's close."""
    units = {"perp": pair_unit(spot=False, stressed=stressed), "spot": pair_unit(spot=True, stressed=stressed)}
    links = getattr(market, "spot_of", None) or {}
    spots = getattr(market, "spot", None) or {}

    def legs(symbol: str, day: date) -> tuple[xsb.Bar, xsb.Bar, float] | None:
        link = links.get(symbol)
        if link is None:
            return None
        perp, spot = (market.bars.get(symbol) or {}).get(day), (spots.get(link[0]) or {}).get(day)
        return None if perp is None or spot is None else (perp, spot, link[1])

    def note(kind: str, **row: Any) -> None:
        if log is not None:
            log.setdefault(kind, []).append(row)

    held: dict[str, tuple[float, float, float]] = {}     # coin -> (weight, perp open at the last mark, spot open at it)
    daily: dict[date, dict[str, float]] = {}
    for day in xsb.held_days(start, end):
        decision = day - timedelta(days=1)
        trade_cost = 0.0
        if is_decision(signal, decision, 1):
            target = weigher(market, monthly.get(date(decision.year, decision.month, 1), ()), decision, signal, seed=None)
            opens = {s: both for s in set(held) | set(target) if (both := legs(s, day)) is not None}
            now = {s: (w * opens[s][0].open / perp_entry, w * opens[s][1].open / spot_entry)
                   for s, (w, perp_entry, spot_entry) in held.items() if s in opens}
            enter = {s: w for s, w in target.items() if s in opens}
            for symbol in set(now) | set(enter):
                short, long = now.get(symbol, (0.0, 0.0))
                want = enter.get(symbol, 0.0)
                trade_cost += abs(want - short) * units["perp"] + abs(want - long) * units["spot"]
            held = {s: (w, opens[s][0].open, opens[s][1].open) for s, w in enter.items()}
        if not held and not trade_cost:
            continue
        gross = funding = exit_cost = 0.0
        gone: list[str] = []
        for symbol, (w, perp_entry, spot_entry) in held.items():
            today, tomorrow = legs(symbol, day), legs(symbol, day + timedelta(days=1))
            if today is None:
                gone.append(symbol)
                continue
            perp, spot, multiple = today
            spot_day = w * (spot.close - spot.open) / spot_entry
            perp_day = -w * (perp.close - perp.open) / perp_entry
            both_sold = w * (perp.close / perp_entry * units["perp"] + spot.close / spot_entry * units["spot"])
            if perp.high is not None and perp.high >= BASIS_LIQUIDATION * perp_entry:
                margin_left = w * max(0.0, 2 - perp.open / perp_entry)
                sold = w * spot.close / spot_entry * units["spot"]
                gross += spot_day - margin_left
                exit_cost += sold
                gone.append(symbol)
                note("liquidations", day=day.isoformat(), symbol=symbol, weight=round(w, 4),
                     net=round(spot_day - margin_left - sold, 6))
            elif spot.close <= 0 or abs(perp.close / (spot.close * multiple) - 1) > lab.sp.PRICE_BAND:
                printed = spot_day + perp_day
                gross += min(0.0, printed)
                exit_cost += both_sold
                gone.append(symbol)
                note("out_of_band", day=day.isoformat(), symbol=symbol, weight=round(w, 4), perp_close=perp.close,
                     spot_close=spot.close * multiple, printed=round(printed, 6), counted=round(min(0.0, printed), 6))
            else:
                if tomorrow is None:                  # a leg stops here: out at today's close
                    gross += spot_day + perp_day
                    exit_cost += both_sold
                    gone.append(symbol)
                    after = day + timedelta(days=1)
                    if day < end:                     # the span's own last day ends every pair: not a leg ending
                        note("leg_ended", day=day.isoformat(), symbol=symbol,
                             leg="perp" if (market.bars.get(symbol) or {}).get(after) is None else "spot")
                else:
                    gross += w * ((tomorrow[1].open - spot.open) / spot_entry - (tomorrow[0].open - perp.open) / perp_entry)
                rate, _known = xsb.funding_on(market, symbol, day)
                funding += w * perp.open / perp_entry * rate
        for symbol in gone:
            held.pop(symbol)
        daily[day] = {"gross": gross, "cost": trade_cost + exit_cost, "funding": funding,
                      "net": gross - trade_cost - exit_cost + funding}
    return {"daily": daily}


def basis_counts(market: xsb.Market, span: tuple[date, date] = SPAN, *, tail: BasisTail | None = None) -> dict[str, Any]:
    """What the pair book would stand on, with nothing earned after a decision in it: decisions, names, spells, how
    much of the pool is held, the trailing funding (the signal) of what is held and of what enters, and how often
    the tenth's edge or the median sits in a tie. No tally against any funding level: that is H-F2's count. The
    stop rules are judged here, and so is the label for a book that holds too much of the pool to be a tail."""
    tail = tail or BasisTail(market, span)
    years: dict[str, dict[str, Any]] = {str(y): {"decisions": 0, "active_decisions": 0, "names": [], "invested": [],
                                                 "pool": [], "held_share": [], "tail_share": [], "spells": 0,
                                                 "held_funding": [], "entered_funding": [], "at_median": [],
                                                 "decisions_with_a_tie_at_the_tenth": 0, "unfunded_coin_decisions": 0}
                                        for y in range(span[0].year, span[1].year + 1)}
    pooled = unfunded_total = l15_pooled = 0
    lengths: list[int] = []
    running: dict[str, int] = {}
    shares: list[float] = []
    for day in tail.days:
        row = years.get(str(day.year))
        if row is None:
            continue
        pool, held = tail.pool(day), tail.held(day)
        row["decisions"] += 1
        row["pool"].append(len(pool))
        row["unfunded_coin_decisions"] += tail.unfunded(day)
        row["invested"].append(min(1.0, len(held) * DEEP_NAME_CAP))
        row["decisions_with_a_tie_at_the_tenth"] += day in tail.tied
        pooled, unfunded_total, l15_pooled = pooled + len(pool), unfunded_total + tail.unfunded(day), l15_pooled + tail.l15_pool(day)
        if pool:
            middle = statistics.median(pool.values())
            row["held_share"].append(len(held) / len(pool))
            row["tail_share"].append(len(tail.tail(day)) / len(pool))
            row["at_median"].append(sum(1 for v in pool.values() if v == middle) / len(pool))
            shares.append(len(held) / len(pool))
        for symbol in list(running):
            if symbol not in held:
                lengths.append(running.pop(symbol))
        for symbol in held:
            if symbol not in running:
                row["spells"] += 1
                row["entered_funding"].append(pool[symbol])
            running[symbol] = running.get(symbol, 0) + 1
            row["held_funding"].append(pool[symbol])
        if held:
            row["active_decisions"] += 1
            row["names"].append(len(held))
    lengths.extend(running.values())

    def mean(values: Sequence[float], digits: int) -> float | None:
        return round(statistics.fmean(values), digits) if values else None

    for row in years.values():
        names, pool_sizes = row.pop("names"), row.pop("pool")
        row["names_held_median"] = statistics.median(names) if names else 0
        row["invested_share_mean"] = mean(row.pop("invested"), 3) or 0.0
        row["pool_median"] = statistics.median(pool_sizes) if pool_sizes else 0
        row["held_share_of_pool_mean"] = mean(row.pop("held_share"), 3)
        row["tail_share_of_pool_mean"] = mean(row.pop("tail_share"), 3)
        row["pool_share_at_the_median_value_mean"] = mean(row.pop("at_median"), 3)
        row["held_trailing_funding_mean"] = mean(row.pop("held_funding"), 5)
        row["entered_trailing_funding_mean"] = mean(row.pop("entered_funding"), 5)
    known = pooled / (pooled + unfunded_total) if pooled + unfunded_total else None
    thin = [str(y) for y in LATER_YEARS if years.get(str(y), {}).get("active_decisions", 0) < BASIS_MIN_ACTIVE]
    stops = [text for wrong, text in (
        (known is None or known < DEEP_MIN_FUNDING_KNOWN, "too many of the pool's coins have no funding on file"),
        (bool(thin), "the book holds a pair at too few decisions in " + ", ".join(thin)),
    ) if wrong]
    held_share = mean(shares, 3)
    return {"decisions": len(tail.days), "active_decisions": sum(r["active_decisions"] for r in years.values()),
            "spells": len(lengths), "spell_weeks_median": statistics.median(lengths) if lengths else 0,
            "spell_weeks_mean": mean(lengths, 2), "funding_known_share": None if known is None else round(known, 3),
            "pool_beside_l15s_pool": round(pooled / l15_pooled, 3) if l15_pooled else None,
            "held_share_of_pool_mean": held_share, "not_a_tail_at": BASIS_NOT_A_TAIL,
            "not_a_tail": held_share is not None and held_share >= BASIS_NOT_A_TAIL, "by_year": years,
            "last_day_in_market": lab.last_day(market).isoformat() if market.bars else None,
            "stop": stops, "returns_computed": False}


def basis_run(market: xsb.Market, span: tuple[date, date] = SPAN, *, placebos: int = BASIS_PLACEBOS) -> dict[str, Any]:
    """The pair book net of stressed costs on both legs, beside the same book on other pool coins, through rung 2's
    three conditions and rung 3. A year the book is flat in counts as zero. Refused when the counts say stop."""
    tail = BasisTail(market, span)
    counts = basis_counts(market, span, tail=tail)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    log: dict[str, list[dict[str, Any]]] = {"liquidations": [], "out_of_band": [], "leg_ended": []}
    report = measure(market, basis_book(tail), span, simulate=functools.partial(simulate_pairs, log=log))
    years = {str(y): report["years_total_position_pct"].get(str(y), 0.0) for y in range(span[0].year, span[1].year + 1)}
    report = {**report, "years_total_position_pct": years, "stability": stability(years)}
    side = ("annual_sharpe", "total_position_annual_pct")
    rows = [tuple(r[k] for k in side) for r in
            (measure(market, basis_book(tail, placebo=f"plain:{k}"), span, simulate=simulate_pairs) for k in range(placebos))]
    nets = [row[1] for row in rows if row[1] is not None]
    rungs = {"2a_entry": report["clears_entry"], "2b_later_years": later_years(years),
             "2c_beside_placebos": beside_nulls(report["annual_sharpe"], [row[0] for row in rows]),
             "3_stability": report["stability"]}
    ladder = bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"] and rungs["2c_beside_placebos"]["passes"]
                  and rungs["3_stability"]["passes"])
    price = round(_before_costs(report), 2)
    earned = price + report["funding_pct"]
    carried = earned > 0 and report["funding_pct"] >= DEEP_CARRY_SHARE * earned
    engine = measure(market, basis_book(tail), span, simulate=functools.partial(simulate_pairs, stressed=False))
    return {**report, "hypothesis": BASIS_NAMES[0], "logic": BASIS_NAMES[1], "counts": counts, "rungs": rungs,
            "legs": {"price_pct": price, "funding_pct": report["funding_pct"], "cost_pct": report["cost_pct"]},
            "funding_under_cost": report["funding_pct"] < report["cost_pct"],
            "price_loss_over_funding": price < 0 and -price > report["funding_pct"],
            "liquidations": {"count": len(log["liquidations"]),
                             "net_pct": round(sum(r["net"] for r in log["liquidations"]) * 100, 2),
                             "events": log["liquidations"]},
            "out_of_band": {"count": len(log["out_of_band"]),
                            "printed_gain_not_counted_pct": round(sum(r["printed"] - r["counted"] for r in log["out_of_band"]) * 100, 2),
                            "counted_pct": round(sum(r["counted"] for r in log["out_of_band"]) * 100, 2),
                            "days": log["out_of_band"]},
            "legs_ended": {leg: sum(1 for r in log["leg_ended"] if r["leg"] == leg) for leg in ("perp", "spot")},
            "placebo_net_total_position_annual_pct_mean": round(statistics.fmean(nets), 2) if nets else None,
            "at_engine_cost": {k: engine[k] for k in side},
            "not_a_tail": counts["not_a_tail"], "passes": ladder,
            "reading": "closed" if not ladder else "passes_on_carry" if carried else "passes_on_price"}


# --- L21: M04's score on the next tier (round 17, hypothesis H-M1) --------------------------------------------------------

WIDE_SPAN = lab.ms.DEV_LONG                # the span M04 was developed on; positioning barely exists before it
WIDE_TIER = "rank31_100"                   # the month's ranks 31 to 100 by trailing volume: no coin of that month's top 30
WIDE_SCORE = "M04"                         # the registered candidate whose score and basket rule are imported, not copied
WIDE_NULLS = 300
WIDE_MIN_ACTIVE = 26                       # decisions with a book each year of the span needs, or nothing is measured
WIDE_MIN_RANKED = 2 / 3                    # of a year's member coin-decisions must be ranked (the features' own MIN_SHARE)
WIDE_TURNOVER_NULLS = 20                   # null books whose turnover the counts print beside the book's
WIDE_TURNOVER_BAND = (0.8, 1.25)           # book turnover / null turnover inside it: the p is about what is picked
WIDE_NAMES = ("H-M1", "L21")
UNSERVED, VALUELESS, UNEXPLAINED = ("the archive serves no file for a day the score reads",
                                    "a file is on disk without the value", "unexplained")


def with_positioning(cache: Path, market: xsb.Market, span: tuple[date, date] = WIDE_SPAN) -> xsb.Market | None:
    """``market`` with the derived daily positioning values hung on it, and the days the archive answered 404 for,
    both cut at the span's end; None when no derived value is on disk (``metrics_basket_search build`` writes them)."""
    daily = lab.ms.load_daily(cache)
    if not daily:
        return None
    market.metrics = {s: {d: v for d, v in days.items() if d <= span[1]} for s, days in daily.items()}
    try:
        names = json.loads((cache / "archive-metrics" / lab.ba.MISSING_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        names = {}
    unserved: dict[str, set[date]] = {}
    for symbol, files in names.items():
        for name in files:
            try:
                day = date.fromisoformat(str(name)[-14:-4])
            except ValueError:
                continue
            if day <= span[1]:
                unserved.setdefault(symbol, set()).add(day)
    market.metrics_unserved = unserved
    return market


class WideTier:
    """M04's book on the coins of the next tier. The score, its features and the basket rule are the registered
    candidate's own objects (``metrics_basket_search.CANDIDATES[WIDE_SCORE]`` through ``basket_search.weigher``);
    only the members differ: each month's :data:`WIDE_TIER`, none of which is in that month's top 30."""

    def __init__(self, market: xsb.Market, span: tuple[date, date] = WIDE_SPAN) -> None:
        self.market, self.span = market, span
        self.candidate = lab.ms.CANDIDATES[WIDE_SCORE]
        self.monthly = {m: tuple(v) for m, v in lab.tier_members(market, span)[WIDE_TIER].items()}
        self.days = [d for d in sundays(span) if span[0] - timedelta(days=1) <= d <= span[1]]
        self._inner = bs.weigher(self.candidate, lab.ms.FEATURES)
        self._ranked: dict[date, frozenset[str]] = {}
        self._noise: tuple[str, dict[str, list[float]]] = ("", {})

    def members(self, day: date) -> tuple[str, ...]:
        return self.monthly.get(date(day.year, day.month, 1), ())

    def ranked(self, day: date) -> frozenset[str]:
        """The members the score can rank at ``day``'s close: the ones with every feature."""
        if day not in self._ranked:
            self._ranked[day] = frozenset(bs.scores(self.market, self.members(day), day, self.candidate, lab.ms.FEATURES))
        return self._ranked[day]

    def book(self) -> Callable[..., dict[str, float]]:
        def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                    *, seed: str | None = None) -> dict[str, float]:
            return self._inner(market, self.members(day), day, signal)
        return weights

    def _noise_of(self, seed: str, symbol: str) -> list[float]:
        """Running sums of one coin's daily noise over the span and the lookback before it: a stream per seed and
        coin, so a value does not depend on which days were asked first."""
        if self._noise[0] != seed:
            self._noise = (seed, {})
        sums = self._noise[1].get(symbol)
        if sums is None:
            rng = random.Random(f"{seed}:{symbol}")
            total, sums = 0.0, [0.0]
            for _ in range((self.span[1] - self.span[0]).days + 1 + self.candidate.lookback):
                total += rng.gauss(0.0, 1.0)
                sums.append(total)
            self._noise[1][symbol] = sums
        return sums

    def null(self, seed: str) -> Callable[..., dict[str, float]]:
        """The same basket rule on a score with nothing in it: each coin's noise averaged over the score's own
        lookback, so it changes from week to week about as slowly as a trailing feature does (a score redrawn
        every week would trade several times as much and lose to the book on costs alone). It ranks exactly the
        coins the real score ranks."""
        lookback = self.candidate.lookback

        def feature(market: xsb.Market, symbol: str, day: date, _lookback: int) -> float | None:
            if symbol not in self.ranked(day):
                return None
            sums = self._noise_of(seed, symbol)
            at = (day - self.span[0]).days + 1 + lookback
            return (sums[at] - sums[at - lookback]) / lookback if lookback <= at < len(sums) else None

        inner = bs.weigher(bs.Candidate(why="null", features=(("noise", 1.0),), lookback=lookback, long_low=True),
                           {"noise": feature})

        def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                    *, seed: str | None = None) -> dict[str, float]:
            return inner(market, self.members(day), day, signal)
        return weights

    def why_unranked(self, symbol: str, day: date) -> str:
        """The named cause a member has no score at ``day``: of the days the score reads, one the archive does not
        serve, or one whose file carries no value. Anything else is unexplained (a file not fetched or not built)."""
        absent, unexplained = self.gaps(symbol, day)
        return UNEXPLAINED if unexplained else UNSERVED if absent else VALUELESS

    def gaps(self, symbol: str, day: date) -> tuple[int, int]:
        """Of the days the score reads at ``day`` (the lookback and the day it grows from): how many have no file's
        value on disk, and how many of those the archive was never recorded as not serving."""
        days = (getattr(self.market, "metrics", None) or {}).get(symbol) or {}
        unserved = (getattr(self.market, "metrics_unserved", None) or {}).get(symbol) or set()
        absent = [d for d in (day - timedelta(days=k) for k in range(self.candidate.lookback + 1)) if d not in days]
        return len(absent), sum(1 for d in absent if d not in unserved)

    def turnover(self, weigher: Callable[..., dict[str, float]]) -> float | None:
        """Mean over consecutive decisions of half the summed change in weights: 0 holds, 2 replaces both sides."""
        moves, before = [], None
        for day in self.days:
            now = weigher(self.market, (), day, bs.CADENCE)
            if before and now:
                moves.append(sum(abs(now.get(s, 0.0) - before.get(s, 0.0)) for s in set(now) | set(before)) / 2)
            before = now
        return round(statistics.fmean(moves), 4) if moves else None


def wide_counts(market: xsb.Market, span: tuple[date, date] = WIDE_SPAN, *, tier: WideTier | None = None) -> dict[str, Any]:
    """What the book would stand on, with nothing earned after a decision in it: members, how many the score ranks
    and why the others are not ranked, the side size, and how much the book trades beside its null books. Every
    member's window is checked, ranked or not: a score tolerates missing days, so a hole left by an incomplete
    fetch would otherwise thin the windows unseen. The stop rules are judged here."""
    tier = tier or WideTier(market, span)
    years: dict[str, dict[str, Any]] = {str(y): {"decisions": 0, "active_decisions": 0, "members": [], "ranked": [],
                                                 "side": [], "member_coin_decisions": 0, "ranked_coin_decisions": 0,
                                                 "unranked": {}, "days_read_without_a_file_or_a_cause": 0}
                                        for y in range(span[0].year, span[1].year + 1)}
    book = tier.book()
    for day in tier.days:
        row = years.get(str(day.year))
        if row is None:
            continue
        members, ranked = tier.members(day), tier.ranked(day)
        weights = book(market, (), day, bs.CADENCE)
        row["decisions"] += 1
        row["members"].append(len(members))
        row["ranked"].append(len(ranked))
        row["member_coin_decisions"] += len(members)
        row["ranked_coin_decisions"] += len(ranked)
        if weights:
            row["active_decisions"] += 1
            row["side"].append(sum(1 for w in weights.values() if w > 0))
        for symbol in members:
            holes = tier.gaps(symbol, day)[1]
            row["days_read_without_a_file_or_a_cause"] += holes
            if symbol not in ranked:
                cause = UNEXPLAINED if holes else tier.why_unranked(symbol, day)
                row["unranked"][cause] = row["unranked"].get(cause, 0) + 1
    thin, sparse, unexplained = [], [], 0
    for year, row in years.items():
        members, ranked, side = row.pop("members"), row.pop("ranked"), row.pop("side")
        row["members_median"] = statistics.median(members) if members else 0
        row["ranked_median"] = statistics.median(ranked) if ranked else 0
        row["side_median"] = statistics.median(side) if side else 0
        share = row["ranked_coin_decisions"] / row["member_coin_decisions"] if row["member_coin_decisions"] else None
        row["ranked_share"] = None if share is None else round(share, 3)
        unexplained += row["days_read_without_a_file_or_a_cause"]
        if row["active_decisions"] < WIDE_MIN_ACTIVE:
            thin.append(year)
        if share is None or share < WIDE_MIN_RANKED:
            sparse.append(year)
    own = tier.turnover(book)
    others = [t for t in (tier.turnover(tier.null(f"turnover:{k}")) for k in range(WIDE_TURNOVER_NULLS)) if t is not None]
    beside = round(statistics.fmean(others), 4) if others else None
    ratio = round(own / beside, 3) if own is not None and beside else None
    stops = [text for wrong, text in (
        (unexplained > 0, f"{unexplained} day(s) a member's score reads have no file and no named cause: fetch or build is incomplete"),
        (bool(sparse), "the score ranks too few of the tier's coins in " + ", ".join(sparse)),
        (bool(thin), "the book stands at too few decisions in " + ", ".join(thin)),
    ) if wrong]
    return {"decisions": len(tier.days), "tier": WIDE_TIER, "score": WIDE_SCORE, "by_year": years,
            "turnover": {"book": own, "null_books_mean": beside, "null_books": len(others), "ratio": ratio,
                         "band": list(WIDE_TURNOVER_BAND),
                         "alike": ratio is not None and WIDE_TURNOVER_BAND[0] <= ratio <= WIDE_TURNOVER_BAND[1]},
            "last_day_in_market": lab.last_day(market).isoformat() if market.bars else None,
            "stop": stops, "returns_computed": False}


def wide_run(market: xsb.Market, span: tuple[date, date] = WIDE_SPAN, *, nulls: int = WIDE_NULLS) -> dict[str, Any]:
    """M04's book on the next tier, held and net of stressed costs, beside the same basket rule on scores with
    nothing in them, through rung 2's three conditions and rung 3. Refused when the counts say stop. The value under
    the accounting and cost M04 itself was measured with is printed beside it and judged by nothing."""
    tier = WideTier(market, span)
    counts = wide_counts(market, span, tier=tier)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    stressed = functools.partial(simulate_held, unit_of=listing_unit)

    def whole(report: dict[str, Any]) -> dict[str, Any]:
        years = {str(y): report["years_total_position_pct"].get(str(y), 0.0) for y in range(span[0].year, span[1].year + 1)}
        return {**report, "years_total_position_pct": years, "stability": stability(years)}

    report = whole(measure(market, tier.book(), span, simulate=stressed))
    side = ("annual_sharpe", "total_position_annual_pct")
    rows = [tuple(r[k] for k in side) for r in
            (measure(market, tier.null(f"wide:{k}"), span, simulate=stressed) for k in range(nulls))]
    nets = [row[1] for row in rows if row[1] is not None]
    rungs = {"2a_entry": report["clears_entry"], "2b_later_years": later_years(report["years_total_position_pct"]),
             "2c_beside_null_books": beside_nulls(report["annual_sharpe"], [row[0] for row in rows]),
             "3_stability": report["stability"]}
    ladder = bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"] and rungs["2c_beside_null_books"]["passes"]
                  and rungs["3_stability"]["passes"])
    price = round(_before_costs(report), 2)
    engine = whole(measure(market, tier.book(), span))
    alike = counts["turnover"]["alike"]
    return {**report, "hypothesis": WIDE_NAMES[0], "logic": WIDE_NAMES[1], "counts": counts, "rungs": rungs,
            "legs": {"price_pct": price, "funding_pct": report["funding_pct"], "cost_pct": report["cost_pct"]},
            "funding_carried_it": price <= 0 < report["funding_pct"],
            "null_net_total_position_annual_pct_mean": round(statistics.fmean(nets), 2) if nets else None,
            "as_m04_was_measured": {k: engine[k] for k in (*side, "years_total_position_pct", "cost_pct", "funding_pct")},
            "held_at_engine_cost": {k: v for k, v in measure(market, tier.book(), span, simulate=simulate_held).items() if k in side},
            "passes": ladder,
            "reading": "closed" if not ladder else "passes" if alike else "passes_beside_null_books_that_trade_differently"}


# --- L22: the month's reversal on the next tier (round 34, hypothesis H-R2) ----------------------------------------------

MID_TIER = "rank31_100"                    # the map's own tier: the cell that met the lead rule is read on these coins
MID_VARIABLE = "momentum_30"               # the mapped variable itself: the 30-day return to the decision day's close
MID_NULLS = 300
MID_MIN_ACTIVE = 26                        # decisions with a book each of LATER_YEARS needs, or nothing is measured
MID_MIN_FUNDING_KNOWN = 0.9                # of the ranked coin-decisions must have funding on file
MID_TURNOVER_NULLS = 20
MID_TURNOVER_BAND = (0.8, 1.25)            # book turnover / null turnover inside it: the p is about what is picked
MID_NAMES = ("H-R2", "L22")


class MidTier:
    """The map's rank 31-100 members and its 30-day momentum, as mapped: no filter is added, so the book stands on
    the coins the cell was read on. Long what fell, short what rose, by L1's rank weights."""

    def __init__(self, market: xsb.Market, span: tuple[date, date] = SPAN) -> None:
        self.market, self.span = market, span
        self.monthly = {m: tuple(v) for m, v in lab.tier_members(market, span)[MID_TIER].items()}
        self.days = [d for d in sundays(span) if span[0] - timedelta(days=1) <= d <= span[1]]
        self.read = lab.variables()[MID_VARIABLE][1]
        self._ranked: dict[date, frozenset[str]] = {}
        self._noise: tuple[str, dict[str, list[float]]] = ("", {})

    def members(self, day: date) -> tuple[str, ...]:
        return self.monthly.get(date(day.year, day.month, 1), ())

    def ranked(self, day: date) -> frozenset[str]:
        if day not in self._ranked:
            self._ranked[day] = frozenset(s for s in self.members(day) if self.read(self.market, s, day) is not None)
        return self._ranked[day]

    def _weigher(self, read: lab.Variable) -> Callable[..., dict[str, float]]:
        inner = book(read, lambda _day: -1)

        def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                    *, seed: str | None = None) -> dict[str, float]:
            return inner(market, self.members(day), day, signal, seed=seed)
        return weights

    def book(self) -> Callable[..., dict[str, float]]:
        return self._weigher(self.read)

    def null(self, seed: str) -> Callable[..., dict[str, float]]:
        """The same book on a variable with nothing in it: each coin's daily noise summed over the variable's own
        30 days, so its ranks last from week to week as a trailing return's do (round 17's construction; a variable
        redrawn every week would trade several times as much and lose to the book on costs alone). It has a value
        exactly where the real variable has one."""
        def noise(market: xsb.Market, symbol: str, day: date) -> float | None:
            if symbol not in self.ranked(day):
                return None
            if self._noise[0] != seed:
                self._noise = (seed, {})
            sums = self._noise[1].get(symbol)
            if sums is None:
                rng = random.Random(f"{seed}:{symbol}")
                total, sums = 0.0, [0.0]
                for _ in range((self.span[1] - self.span[0]).days + 2 + lab.LOOKBACK):
                    total += rng.gauss(0.0, 1.0)
                    sums.append(total)
                self._noise[1][symbol] = sums
            at = (day - self.span[0]).days + 1 + lab.LOOKBACK
            return sums[at] - sums[at - lab.LOOKBACK] if lab.LOOKBACK <= at < len(sums) else None
        return self._weigher(noise)

    def turnover(self, weigher: Callable[..., dict[str, float]]) -> float | None:
        """Mean over consecutive decisions of half the summed change in weights: 0 holds, 2 replaces both sides."""
        moves, before = [], None
        for day in self.days:
            now = weigher(self.market, (), day, bs.CADENCE)
            if before and now:
                moves.append(sum(abs(now.get(s, 0.0) - before.get(s, 0.0)) for s in set(now) | set(before)) / 2)
            before = now
        return round(statistics.fmean(moves), 4) if moves else None


def mid_counts(market: xsb.Market, span: tuple[date, date] = SPAN, *, tier: MidTier | None = None) -> dict[str, Any]:
    """What the book would stand on, with nothing earned after a decision in it: members, how many the variable
    ranks, how many of those have funding on file, the side size, and how much the book trades beside null books.
    The stop rules are judged here."""
    tier = tier or MidTier(market, span)
    years: dict[str, dict[str, Any]] = {str(y): {"decisions": 0, "active_decisions": 0, "members": [], "ranked": [],
                                                 "side": []} for y in range(span[0].year, span[1].year + 1)}
    weigher = tier.book()
    held = unfunded = 0
    for day in tier.days:
        row = years.get(str(day.year))
        if row is None:
            continue
        ranked = tier.ranked(day)
        weights = weigher(market, (), day, bs.CADENCE)
        row["decisions"] += 1
        row["members"].append(len(tier.members(day)))
        row["ranked"].append(len(ranked))
        held += len(ranked)
        unfunded += sum(1 for s in ranked if market.funding_day(s) is None)
        if weights:
            row["active_decisions"] += 1
            row["side"].append(sum(1 for w in weights.values() if w > 0))
    for row in years.values():
        for key in ("members", "ranked", "side"):
            values = row.pop(key)
            row[f"{key}_median"] = statistics.median(values) if values else 0
    known = 1 - unfunded / held if held else None
    thin = [str(y) for y in LATER_YEARS if years.get(str(y), {}).get("active_decisions", 0) < MID_MIN_ACTIVE]
    own = tier.turnover(weigher)
    others = [t for t in (tier.turnover(tier.null(f"turnover:{k}")) for k in range(MID_TURNOVER_NULLS)) if t is not None]
    beside = round(statistics.fmean(others), 4) if others else None
    ratio = round(own / beside, 3) if own is not None and beside else None
    unit = (xsb.cost.DEFAULT_TAKER_FEE_BPS + LISTING_SLIPPAGE_BPS) / 10_000
    stops = [text for wrong, text in (
        (known is None or known < MID_MIN_FUNDING_KNOWN, "too many of the ranked coins have no funding on file"),
        (bool(thin), "the book stands at too few decisions in " + ", ".join(thin)),
    ) if wrong]
    return {"decisions": len(tier.days), "tier": MID_TIER, "variable": MID_VARIABLE, "by_year": years,
            "funding_known_share": None if known is None else round(known, 4),
            "turnover": {"book": own, "null_books_mean": beside, "null_books": len(others), "ratio": ratio,
                         "band": list(MID_TURNOVER_BAND),
                         "alike": ratio is not None and MID_TURNOVER_BAND[0] <= ratio <= MID_TURNOVER_BAND[1]},
            # two sides traded, 52 decisions a year, on a position of POSITION_TOTAL: weights only, no price in it
            "cost_from_turnover_total_position_annual_pct":
                None if own is None else round(own * 2 * unit * 52 / bs.POSITION_TOTAL * 100, 2),
            "last_day_in_market": lab.last_day(market).isoformat() if market.bars else None,
            "stop": stops, "returns_computed": False}


def mid_run(market: xsb.Market, span: tuple[date, date] = SPAN, *, nulls: int = MID_NULLS) -> dict[str, Any]:
    """The month's reversal on the next tier, held and net of stressed costs, beside the same book on variables with
    nothing in them, through rung 2's three conditions and rung 3. Refused when the counts say stop. The value at
    the engine's cost is printed beside it and is read only by the reading table."""
    tier = MidTier(market, span)
    counts = mid_counts(market, span, tier=tier)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    stressed = functools.partial(simulate_held, unit_of=listing_unit)

    def whole(report: dict[str, Any]) -> dict[str, Any]:
        years = {str(y): report["years_total_position_pct"].get(str(y), 0.0) for y in range(span[0].year, span[1].year + 1)}
        return {**report, "years_total_position_pct": years, "stability": stability(years)}

    report = whole(measure(market, tier.book(), span, simulate=stressed))
    side = ("annual_sharpe", "total_position_annual_pct")
    rows = [tuple(r[k] for k in side) for r in
            (measure(market, tier.null(f"mid:{k}"), span, simulate=stressed) for k in range(nulls))]
    nets = [row[1] for row in rows if row[1] is not None]
    rungs = {"2a_entry": report["clears_entry"], "2b_later_years": later_years(report["years_total_position_pct"]),
             "2c_beside_null_books": beside_nulls(report["annual_sharpe"], [row[0] for row in rows]),
             "3_stability": report["stability"]}
    ladder = bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"] and rungs["2c_beside_null_books"]["passes"]
                  and rungs["3_stability"]["passes"])
    engine = whole(measure(market, tier.book(), span, simulate=simulate_held))
    alike = counts["turnover"]["alike"]
    lead = not ladder and bool(engine["clears_entry"]) and rungs["2c_beside_null_books"]["passes"]
    return {**report, "hypothesis": MID_NAMES[0], "logic": MID_NAMES[1], "counts": counts, "rungs": rungs,
            "legs": {"price_pct": round(_before_costs(report), 2), "funding_pct": report["funding_pct"], "cost_pct": report["cost_pct"]},
            "null_net_total_position_annual_pct_mean": round(statistics.fmean(nets), 2) if nets else None,
            "held_at_engine_cost": {k: engine[k] for k in (*side, "clears_entry", "cost_pct", "years_total_position_pct")},
            "passes": ladder,
            "reading": ("passes" if alike else "passes_beside_null_books_that_trade_differently") if ladder
                       else "cost_dependent_lead" if lead else "closed"}


# --- the sweep on the map's second tier (round 36, section 52) ---------------------------------------------------------

TIER_SWEEP_TIER = MID_TIER                 # the map's ranks 31 to 100, as the map reads them: nothing filtered
TIER_SWEEP_NULLS = 600                     # one class: a value fixed per coin, the slowest a rank book can trade
TIER_SWEEP_MIN_MONTHS = 24                 # complete months a book needs: a yearly rate under two years is one year's
TIER_SWEEP_TURNOVER_NULLS = 20
# Registered variables no book is built from on this tier, each with the record that says so.
TIER_SWEEP_OUT: dict[str, str] = {
    **dict.fromkeys(("vol_30", "idio_vol_30", "max_30", "skew_30"),
                    "the closed volatility cluster: no more books from it (section 20)"),
    **dict.fromkeys(("range_30", "beta_30", "extreme_days_30"),
                    "read as kin of the closed volatility cluster (section 33.1)"),
    **dict.fromkeys(("oi_growth_30", "ls_level_30"),
                    "H-M1's variables: on this tier they are not built into a book (section 32.2)"),
    "momentum_30": "H-R2's own book: the gate, not a new reading (section 49)",
    **dict.fromkeys(("momentum_7", "momentum_90"),
                    "H-R2 at another window: its registration says the window is never changed (section 49)"),
    "spread_change_30": "the top tier's lead, not put on the ladder (D10): never read again on another tier (section 46)",
    "trade_size_position_30": "the top tier's runner-up: left alone (section 45)",
    **dict.fromkeys(("imbalance_1_30", "imbalance_5_30", "depth_growth_30"), "no depth files on this tier (D11)"),
}


def tier_sweep_names() -> dict[str, tuple[str, lab.Variable]]:
    """The registered variables a book is built from on the second tier: all but :data:`TIER_SWEEP_OUT`."""
    registered = lab.variables()
    unknown = sorted(set(TIER_SWEEP_OUT) - set(registered))
    if unknown:
        raise ValueError(f"left-out names that are not registered: {unknown}")
    return {name: body for name, body in registered.items() if name not in TIER_SWEEP_OUT}


def _month(day: date) -> str:
    return day.strftime("%Y-%m")


class TierSweep:
    """H-R2's book (L22) for any variable: the map's second tier as it is, L1's rank weights over every ranked member,
    weekly, held, every coin at the stressed cost. A book is read on its own span: from the first day of the month
    after its first decision with weights to the span's end, so a variable whose files begin late is not averaged
    with empty months, and the null books are cut to the same months.

    ``members`` (round 40) gives another tier's members per decision day, and ``name`` names it; without them the
    tier is the map's second, as round 36 read it."""

    def __init__(self, market: xsb.Market, span: tuple[date, date] = SPAN, *,
                 members: Callable[[date], Sequence[str]] | None = None, name: str = TIER_SWEEP_TIER) -> None:
        self.market, self.span, self.name = market, span, name
        self._members = members
        self.monthly = ({} if members is not None else
                        {m: tuple(v) for m, v in lab.tier_members(market, span)[TIER_SWEEP_TIER].items()})
        self.days = [d for d in sundays(span) if span[0] - timedelta(days=1) <= d <= span[1]]
        self.ic_days = lab.decisions(span, lab.HORIZONS[0])
        self._forward: dict[date, dict[str, float]] = {}
        self._fixed: tuple[str, dict[str, float]] = ("", {})

    def members(self, day: date) -> tuple[str, ...]:
        if self._members is not None:
            return tuple(self._members(day))
        return self.monthly.get(date(day.year, day.month, 1), ())

    def weigher(self, read: lab.Variable, way: int) -> Callable[..., dict[str, float]]:
        inner = book(read, lambda _day: way)

        def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                    *, seed: str | None = None) -> dict[str, float]:
            return inner(market, self.members(day), day, signal, seed=seed)
        return weights

    def fixed(self, seed: str) -> lab.Variable:
        """A variable with nothing in it that never changes: one draw per coin, wherever the coin has a bar that
        day. Its ranks move only when the tier's members do, so no real book trades less for the same reason."""
        def read(market: xsb.Market, symbol: str, day: date) -> float | None:
            if day not in (market.bars.get(symbol) or {}):
                return None
            if self._fixed[0] != seed:
                self._fixed = (seed, {})
            values = self._fixed[1]
            if symbol not in values:
                values[symbol] = random.Random(f"{seed}:{symbol}").gauss(0.0, 1.0)
            return values[symbol]
        return read

    def first_decision(self, read: lab.Variable) -> date | None:
        """The first decision at which the book has weights."""
        weigher = self.weigher(read, 1)
        return next((d for d in self.days if weigher(self.market, (), d, bs.CADENCE)), None)

    def start(self, read: lab.Variable) -> date | None:
        """The first day of the month after the first decision with weights: the book's own span begins there."""
        first = self.first_decision(read)
        if first is None:
            return None
        return date(first.year + (first.month == 12), first.month % 12 + 1, 1)

    def months(self, start: date | None) -> list[str]:
        return [] if start is None else bs._complete_months(max(start, self.span[0]), self.span[1])

    def forward(self, day: date) -> dict[str, float]:
        if day not in self._forward:
            self._forward[day] = {s: v for s in self.members(day)
                                  if (v := lab.forward_return(self.market, s, day, lab.HORIZONS[0])) is not None}
        return self._forward[day]

    def ics(self, read: lab.Variable) -> dict[date, float]:
        """The variable's rank correlation with the week that follows, per decision that has one (the sweep's rule)."""
        out = {}
        for day in self.ic_days:
            pairs = [(value, forward) for s, forward in self.forward(day).items()
                     if (value := read(self.market, s, day)) is not None]
            if len(pairs) >= lab.MIN_NAMES and (ic := lab.rank_correlation(pairs)) is not None:
                out[day] = ic
        return out

    def monthly_rows(self, read: lab.Variable, way: int, *, every: int = 1,
                     weigher: Callable[..., dict[str, float]] | None = None,
                     blend: float | None = None) -> dict[str, dict[str, float]]:
        """The book over the whole span, summed by calendar month: net, cost and funding. Held, stressed cost.
        ``every`` holds each decision that many weeks (round 41's H-A1: four); ``weigher`` replaces L1's weights;
        ``blend`` moves the book part of the way at each decision (L25, section 93)."""
        sim = simulate_held(self.market, bs.CADENCE, {}, start=self.span[0], end=self.span[1],
                            weigher=weigher or self.weigher(read, way), unit_of=listing_unit, every=every,
                            blend=blend, members_of=self.members if blend is not None else None)
        out: dict[str, dict[str, float]] = {}
        for day, row in sim["daily"].items():
            month = out.setdefault(_month(day), {"net": 0.0, "cost": 0.0, "funding": 0.0})
            for key in month:
                month[key] += row.get(key, 0.0)
        return out

    def turnover(self, read: lab.Variable) -> float | None:
        """Mean over consecutive decisions with weights of half the summed change in weights."""
        weigher, moves, before = self.weigher(read, 1), [], None
        for day in self.days:
            now = weigher(self.market, (), day, bs.CADENCE)
            if before and now:
                moves.append(sum(abs(now.get(s, 0.0) - before.get(s, 0.0)) for s in set(now) | set(before)) / 2)
            before = now
        return round(statistics.fmean(moves), 4) if moves else None


def tier_side(ics: Mapping[date, float], start: date) -> tuple[int, float | None]:
    """The side a book is long on its own span: the sign of its mean rank correlation over the decisions from
    ``start`` on. The same rule for a real variable and a null one."""
    values = [ic for day, ic in ics.items() if day >= start]
    if not values:
        return -1, None
    mean = statistics.fmean(values)
    return (1 if mean > 0 else -1), mean


def tier_reading(rows: Mapping[str, Mapping[str, float]], months: Sequence[str]) -> dict[str, Any]:
    """A book's months as the entry rule reads them: the annual Sharpe of the monthly nets and the yearly rate on
    total position, by :mod:`basket_search`'s own arithmetic."""
    values = [rows.get(m, {}).get("net", 0.0) for m in months]
    sharpe = (round(statistics.fmean(values) / statistics.stdev(values) * math.sqrt(12), 3)
              if len(values) >= 2 and statistics.stdev(values) != 0 else None)
    report: dict[str, Any] = {"annual_sharpe": sharpe, "sum_pct": round(sum(values) * 100, 2), "months": len(values)}
    report["total_position_annual_pct"] = bs.total_position_annual_pct(report["sum_pct"], report["months"])
    report["clears_entry"] = bs.clears_entry(report)
    return report


def _tier_skip(tier: TierSweep, read: lab.Variable) -> tuple[date | None, list[str], str | None]:
    start = tier.start(read)
    months = tier.months(start)
    if len(months) < TIER_SWEEP_MIN_MONTHS:
        return start, months, f"its own span is {len(months)} complete months, under {TIER_SWEEP_MIN_MONTHS}"
    return start, months, None


def tier_sweep_counts(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]],
                      span: tuple[date, date] = SPAN, *, tier: TierSweep | None = None) -> dict[str, Any]:
    """What each book would stand on, with nothing earned after a decision in it: when it begins, how many coins it
    ranks, how many of those are tied at one value, are dated contracts, stand on a bar with no volume or have no
    funding on file, how many coins it ranks beside what a null book ranks on the same days, how many months inside
    its own span have no decision with a book, and how much it trades beside the null books."""
    tier = tier or TierSweep(market, span)
    others = [t for t in (tier.turnover(tier.fixed(f"turnover:{k}")) for k in range(TIER_SWEEP_TURNOVER_NULLS)) if t is not None]
    beside = round(statistics.fmean(others), 4) if others else None
    books: dict[str, Any] = {}
    for name, (group, read) in names.items():
        start, months, skip = _tier_skip(tier, read)
        first = tier.first_decision(read)
        cells = tied = dated = still = unfunded = with_bar = 0
        ranked, active = [], set()
        for day in tier.days:
            if start is None or day < start - timedelta(days=7):
                continue
            values = {s: v for s in tier.members(day) if (v := read(market, s, day)) is not None}
            if len(values) < lab.MIN_NAMES:
                continue
            active.add(_month(day))
            with_bar += sum(1 for s in tier.members(day) if day in market.bars[s])      # what a null book ranks that day
            seen: dict[float, int] = {}
            for v in values.values():
                seen[v] = seen.get(v, 0) + 1
            ranked.append(len(values))
            cells += len(values)
            tied += sum(n for n in seen.values() if n > 1)
            dated += sum(1 for s in values if not s.endswith("USDT"))
            still += sum(1 for s in values if (bar := market.bars[s].get(day)) is not None and bar.quote_volume == 0)
            unfunded += sum(1 for s in values if market.funding_day(s) is None)
        own = tier.turnover(read)
        books[name] = {"group": group, "first_decision": None if first is None else first.isoformat(),
                       "start": None if start is None else start.isoformat(), "months": len(months),
                       "decisions_with_a_book": len(ranked), "ranked_median": statistics.median(ranked) if ranked else 0,
                       "ranked_cells": cells, "ranked_beside_null": round(cells / with_bar, 3) if with_bar else None,
                       "cells_beside_null": with_bar,       # section 69: the share's denominator, so a share on a floor is exact
                       "months_without_a_book": sum(1 for m in months if m not in active),
                       "tied_share": round(tied / cells, 4) if cells else None,
                       "dated_cells": dated, "zero_volume_cells": still,
                       "unfunded_share": round(unfunded / cells, 4) if cells else None,
                       "turnover": own, "turnover_beside_null": round(own / beside, 3) if own is not None and beside else None,
                       **({"skipped": skip} if skip else {})}
    return {"tier": tier.name, "decisions": len(tier.days), "null_turnover_mean": beside, "null_turnover_books": len(others),
            "min_months": TIER_SWEEP_MIN_MONTHS, "books": books, "returns_computed": False}


def tier_sweep(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]],
               span: tuple[date, date] = SPAN, *, tier: TierSweep | None = None) -> dict[str, Any]:
    """Every variable in ``names`` as the tier's book, on its own span, long the side its own rank correlation
    names. A book whose span is too short is named and not built."""
    tier = tier or TierSweep(market, span)
    out: dict[str, Any] = {}
    for name, (group, read) in names.items():
        start, months, skip = _tier_skip(tier, read)
        if skip:
            out[name] = {"group": group, "skipped": skip}
            continue
        ics = tier.ics(read)
        way, mean = tier_side(ics, start)
        if mean is None or sum(1 for d in ics if d >= start) < lab.MIN_DECISIONS:
            out[name] = {"group": group, "skipped": "ranked at too few decisions"}
            continue
        rows = tier.monthly_rows(read, way)
        report = tier_reading(rows, months)
        years = sorted({m[:4] for m in months})
        cost, funding = (sum(rows.get(m, {}).get(k, 0.0) for m in months) * 100 for k in ("cost", "funding"))
        out[name] = {"group": group, "start": start.isoformat(), "long": "high" if way > 0 else "low",
                     "mean_rank_correlation": round(mean, 4), "decisions_ranked": sum(1 for d in ics if d >= start),
                     **report,
                     "years_total_position_pct": {y: round(sum(rows.get(m, {}).get("net", 0.0) for m in months if m[:4] == y)
                                                           * 100 / bs.POSITION_TOTAL, 2) for y in years},
                     "price_pct": round(report["sum_pct"] + cost - funding, 2),
                     "funding_pct": round(funding, 2), "cost_pct": round(cost, 2)}
    return out


def tier_sweep_null(market: xsb.Market, span: tuple[date, date] = SPAN, *, nulls: int = TIER_SWEEP_NULLS,
                    tier: TierSweep | None = None) -> dict[str, Any]:
    """The null books, each kept whole: its rank correlation at every decision and both sides' monthly nets, so it
    can be cut to any book's own span with its side picked on that span."""
    tier = tier or TierSweep(market, span)
    out: dict[str, Any] = {}
    for k in range(nulls):
        read = tier.fixed(f"tier:{k}")
        out[f"tier:{k}"] = {"ics": {d.isoformat(): round(ic, 6) for d, ic in tier.ics(read).items()},
                            **{side: {m: round(row["net"], 8) for m, row in tier.monthly_rows(read, way).items()}
                               for side, way in (("high", 1), ("low", -1))}}
    return out


def tier_sweep_reading(books: Mapping[str, Mapping[str, Any]], null: Mapping[str, Mapping[str, Any]],
                       *, q: float = 0.10) -> dict[str, Any]:
    """Each book beside the same null books cut to its own months, their side picked on those months. A lead is a
    book that survives Benjamini-Hochberg at ``q`` AND clears the entry rule; a survivor under the entry rule is
    named and nothing is built from it."""
    by_start: dict[str, list[float]] = {}

    def null_sharpes(start: str, months: int) -> list[float]:
        if start not in by_start:
            by_start[start] = _null_sharpes(null, start, months)
        return by_start[start]

    rows, skipped = [], {}
    for name, body in books.items():
        if body.get("skipped") or body.get("annual_sharpe") is None:
            skipped[name] = body.get("skipped", "no Sharpe")
            continue
        nulls = null_sharpes(body["start"], body["months"])
        if not nulls:
            skipped[name] = "no null book covers its months"
            continue
        above = sum(1 for v in nulls if v >= body["annual_sharpe"])
        rows.append({"variable": name, **{k: body[k] for k in ("group", "start", "months", "long", "annual_sharpe",
                                                               "total_position_annual_pct", "clears_entry")},
                     "null_books": len(nulls), "null_at_or_above": above, "p": (1 + above) / (1 + len(nulls)),
                     "null_median": nulls[len(nulls) // 2], "null_max": nulls[-1]})
    rows.sort(key=lambda r: (r["p"], -r["annual_sharpe"], r["variable"]))
    cutoff = max((i for i, r in enumerate(rows, start=1) if r["p"] <= q * i / len(rows)), default=0)
    survivors = rows[:cutoff]
    return {"books": len(rows), "skipped": skipped, "q": q, "first_threshold": q / len(rows) if rows else None,
            "p_under_0.05": sum(1 for r in rows if r["p"] < 0.05), "expected_under_0.05_by_chance": round(0.05 * len(rows), 2),
            "clear_entry": [r["variable"] for r in rows if r["clears_entry"]],
            "survive_benjamini_hochberg": [r["variable"] for r in survivors],
            "leads": [r["variable"] for r in survivors if r["clears_entry"]],
            "survivors_under_the_entry_rule": [r["variable"] for r in survivors if not r["clears_entry"]],
            "all": rows}


def tier_sweep_gate(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """H-R2's book through this section's code, over the whole span as H-R2 was read: it must give H-R2's record."""
    return _whole_span(TierSweep(market, span), lab.variables()[MID_VARIABLE][1], -1, span)


def _whole_span(tier: TierSweep, read: lab.Variable, way: int, span: tuple[date, date]) -> dict[str, Any]:
    """A book through the tier sweep's code over every month of the span, a month without a book counting as zero:
    how the closed books (H-R2, H-R1) were read, so a gate can hold the code to their records."""
    rows = tier.monthly_rows(read, way)
    months = bs._complete_months(span[0], span[1])
    report = tier_reading(rows, months)
    years = {str(y): round(sum(row["net"] for m, row in rows.items() if m[:4] == str(y)) * 100 / bs.POSITION_TOTAL, 2)
             for y in range(span[0].year, span[1].year + 1)}
    return {**report, "years_total_position_pct": years,
            "cost_pct": round(sum(row["cost"] for row in rows.values()) * 100, 2),
            "funding_pct": round(sum(row["funding"] for row in rows.values()) * 100, 2)}


TIER_GATE_KEYS = ("annual_sharpe", "sum_pct", "months", "total_position_annual_pct", "clears_entry",
                  "years_total_position_pct", "cost_pct", "funding_pct")


# --- a lead from the tier sweep, before any hypothesis form (round 37, section 53) -------------------------------------

# The book the tier sweep read, exactly: its variable and the side the sweep chose. Nothing here is a variant of it.
TIER_LEADS = {"funding_30": {"long": "low"}}
TIER_LEAD_CLOSED = "momentum_30"           # H-R2's book on this tier, long its low side: the closed book it is laid beside
TIER_LEAD_BESIDE = ("funding_7",)          # printed for the form's "nearest record" line; no rule reads them
TIER_LEAD_ROW_KEYS = ("long", "start", "months", "annual_sharpe", "sum_pct", "total_position_annual_pct", "clears_entry",
                      "years_total_position_pct", "price_pct", "funding_pct", "cost_pct")
TIER_LEAD_TOP = 5                          # coins and months listed at each end


def _only(weigher: Callable[..., dict[str, float]], sign: int) -> Callable[..., dict[str, float]]:
    """The same book with one side's coins alone. In the held accounting every coin earns on its own, so the two
    one-sided books add up to the whole."""
    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        return {s: w for s, w in weigher(market, members, day, signal, seed=seed).items() if w * sign > 0}
    return weights


def tier_lead_check(market: xsb.Market, name: str, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The tier sweep's lead, read again as the same book and taken apart: the row it must reproduce, the side each
    later year's earlier years name and what the book on that side made that year, the two sides' price, funding
    and cost by year, which coins and months carried it, how much stood on bars with no volume, how alike its
    positions are to the closed book's, and how much of each side the closed funding-tail books would have held."""
    registry = lab.variables()
    read, way = registry[name][1], (1 if TIER_LEADS[name]["long"] == "high" else -1)
    tier = TierSweep(market, span)
    start = tier.start(read)
    months = tier.months(start)
    own = tier.weigher(read, way)

    def held(weigher: Callable[..., dict[str, float]], **more: Any) -> dict[date, dict[str, Any]]:
        return simulate_held(market, bs.CADENCE, {}, start=span[0], end=span[1], weigher=weigher, unit_of=listing_unit,
                             **more)["daily"]

    def monthly(daily: Mapping[date, Mapping[str, Any]]) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for day, row in daily.items():
            month = out.setdefault(_month(day), {"net": 0.0, "cost": 0.0, "funding": 0.0})
            for key in month:
                month[key] += row.get(key, 0.0)
        return out

    def yearly(rows: Mapping[str, Mapping[str, float]]) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for m in months:
            row, year = rows.get(m, {}), out.setdefault(m[:4], {"price": 0.0, "funding": 0.0, "cost": 0.0, "net": 0.0})
            net, cost, funding = (row.get(k, 0.0) * 100 / bs.POSITION_TOTAL for k in ("net", "cost", "funding"))
            for key, value in (("price", net + cost - funding), ("funding", funding), ("cost", cost), ("net", net)):
                year[key] += value
        return {y: {k: round(v, 2) for k, v in row.items()} for y, row in out.items()}

    def dead(symbol: str, decision: date) -> str:
        bar = (market.bars.get(symbol) or {}).get(decision)
        return "no_volume" if bar is not None and bar.quote_volume == 0 else "traded"

    by_coin = held(own, leg_of=lambda symbol, _decision: symbol)
    rows = monthly(by_coin)
    report = tier_reading(rows, months)
    values = [rows.get(m, {}).get("net", 0.0) for m in months]
    cost, funding = (sum(rows.get(m, {}).get(k, 0.0) for m in months) * 100 for k in ("cost", "funding"))
    row = {"long": TIER_LEADS[name]["long"], "start": start.isoformat() if start else None, **report,
           "years_total_position_pct": {y: v["net"] for y, v in yearly(rows).items()},
           "price_pct": round(report["sum_pct"] + cost - funding, 2), "funding_pct": round(funding, 2), "cost_pct": round(cost, 2)}
    unrounded = (statistics.fmean(values) / statistics.stdev(values) * math.sqrt(12)
                 if len(values) >= 2 and statistics.stdev(values) != 0 else None)

    # the side the earlier years name, year by year (rung 2(b): later_years)
    ics = tier.ics(read)
    other_rows: dict[str, dict[str, float]] | None = None
    transfer: dict[str, Any] = {}
    for year in LATER_YEARS:
        earlier = [ic for day, ic in ics.items()
                   if start is not None and day >= start and day + timedelta(days=1 + lab.HORIZONS[0]) <= date(year, 1, 1)]
        if len(earlier) < lab.MIN_DECISIONS:
            transfer[str(year)] = {"decisions_before": len(earlier), "long": None, "total_position_pct": None}
            continue
        mean = statistics.fmean(earlier)
        picked = 1 if mean > 0 else -1
        if picked != way and other_rows is None:
            other_rows = monthly(held(tier.weigher(read, -way)))
        source = rows if picked == way else other_rows
        value = sum(source.get(m, {}).get("net", 0.0) for m in months if m[:4] == str(year)) * 100 / bs.POSITION_TOTAL
        transfer[str(year)] = {"decisions_before": len(earlier), "rank_correlation_before": round(mean, 4),
                               "long": "high" if picked > 0 else "low", "same_side_as_the_lead": picked == way,
                               "total_position_pct": round(value, 2)}
    rule = later_years({y: v["total_position_pct"] for y, v in transfer.items()})

    # the two sides, each a book of its own coins
    sides = {label: yearly(monthly(held(_only(own, sign)))) for label, sign in (("long", 1), ("short", -1))}
    whole = yearly(rows)
    before_costs = sum(v["price"] + v["funding"] for v in whole.values())
    received = sum(v["funding"] for v in whole.values())

    # which coins and which months
    coins: dict[str, float] = {}
    for day, body in by_coin.items():
        if _month(day) in months:
            for symbol, value in body.get("legs", {}).items():
                coins[symbol] = coins.get(symbol, 0.0) + value * 100 / bs.POSITION_TOTAL
    ordered = sorted(coins.items(), key=lambda kv: (-kv[1], kv[0]))
    net = sum(coins.values())
    by_month = sorted(((m, rows.get(m, {}).get("net", 0.0) * 100 / bs.POSITION_TOTAL) for m in months), key=lambda kv: (-kv[1], kv[0]))
    still: dict[str, float] = {}
    for day, body in held(own, leg_of=dead).items():
        if _month(day) in months:
            for label, value in body.get("legs", {}).items():
                still[label] = still.get(label, 0.0) + value * 100 / bs.POSITION_TOTAL

    # positions beside the closed book's and the kin's; the closed funding tails' coins on each side
    closed = tier.weigher(registry[TIER_LEAD_CLOSED][1], -1)
    beside = {kin: tier.weigher(registry[kin][1], way) for kin in TIER_LEAD_BESIDE}
    alike: dict[str, list[float]] = {TIER_LEAD_CLOSED: [], **{kin: [] for kin in TIER_LEAD_BESIDE}}
    deep_long, hot_short, decisions = [], [], 0
    for day in tier.days:
        if start is None or day < start - timedelta(days=7):
            continue
        weights = own(market, (), day, bs.CADENCE)
        if not weights:
            continue
        decisions += 1
        for kin, build in ((TIER_LEAD_CLOSED, closed), *beside.items()):
            if (value := _cosine(weights, build(market, (), day, bs.CADENCE))) is not None:
                alike[kin].append(value)
        week = {s: xsb.trailing_funding(market, s, day, DEEP_WINDOW) for s in weights}
        deep_long.append(sum(w for s, w in weights.items() if w > 0 and week[s] is not None and week[s] <= DEEP_FUNDING))
        hot_short.append(sum(-w for s, w in weights.items() if w < 0 and week[s] is not None and week[s] >= HOT_FUNDING))

    def middle(numbers: Sequence[float]) -> float | None:
        return round(statistics.median(numbers), 4) if numbers else None

    first = middle(alike[TIER_LEAD_CLOSED])
    return {"lead": name, "tier": TIER_SWEEP_TIER, "logic": MID_NAMES[1], "row": row, "annual_sharpe_unrounded": unrounded,
            "transfer": {"years": transfer, "later_years": rule},
            "legs_by_year_total_position_pct": {"book": whole, **sides},
            "funding_share_of_return_before_costs": round(received / before_costs, 3) if before_costs > 0 else None,
            "carry_rule": {"share": DEEP_CARRY_SHARE,
                           "funding_carried_it": bool(before_costs > 0 and received >= DEEP_CARRY_SHARE * before_costs)},
            "coins": {"held": len(coins), "net_total_position_pct": round(net, 2),
                      "top": [[s, round(v, 2)] for s, v in ordered[:TIER_LEAD_TOP]],
                      "bottom": [[s, round(v, 2)] for s, v in ordered[-TIER_LEAD_TOP:]],
                      "top_share_of_net": {str(k): round(sum(v for _, v in ordered[:k]) / net, 3) if net else None
                                           for k in (1, 3, TIER_LEAD_TOP)},
                      "gainers": sum(1 for v in coins.values() if v > 0), "losers": sum(1 for v in coins.values() if v < 0)},
            "months": {"top": [[m, round(v, 2)] for m, v in by_month[:TIER_LEAD_TOP]],
                       "bottom": [[m, round(v, 2)] for m, v in by_month[-TIER_LEAD_TOP:]],
                       "top_share_of_net": {str(k): round(sum(v for _, v in by_month[:k]) / net, 3) if net else None
                                            for k in (1, 3, TIER_LEAD_TOP)},
                       "positive": sum(1 for _, v in by_month if v > 0), "of": len(by_month)},
            "on_bars_with_no_volume_total_position_pct": {k: round(v, 2) for k, v in sorted(still.items())},
            "decisions_with_a_book": decisions,
            "positions_beside": {kin: {"decisions": len(v), "median_cosine": middle(v)} for kin, v in alike.items()},
            "closed_book": {"name": TIER_LEAD_CLOSED, "max": LEAD_KIN_MAX,
                            "is_the_closed_book_again": first is not None and abs(first) >= LEAD_KIN_MAX},
            "closed_funding_tails": {"long_weight_in_deep_coins_median": middle(deep_long),
                                     "long_weight_in_deep_coins_mean": round(statistics.fmean(deep_long), 4) if deep_long else None,
                                     "short_weight_in_hot_coins_median": middle(hot_short),
                                     "short_weight_in_hot_coins_mean": round(statistics.fmean(hot_short), 4) if hot_short else None,
                                     "deep_threshold": DEEP_FUNDING, "hot_threshold": HOT_FUNDING, "window_days": DEEP_WINDOW}}


# --- how large an effect the map's two doors can see (round 39, section 56) ---------------------------------------------

# A planted variable is a calibration object: it is built from the very forward return the cell reads, so it looks
# ahead by construction. It is never registered, never ranked beside a real variable and never printed as one.
DOOR_SIZES = (0.0, 0.01, 0.02, 0.03, 0.04, 0.05, 0.065, 0.08, 0.10, 0.13, 0.16)
DOOR_SEEDS = 100
DOOR_SHAPES = ("rank", "raw")              # the forward return's normal score among the members, or the return itself
DOOR_NOISE = ("week", "fixed")             # noise redrawn every decision (a best case), or one draw per coin (persistent)
DOOR_DETECTED = 0.8                        # of the seeds: the share at which a door is said to see a size
DOOR_FALSE_ALARMS = 3                      # of the seeds at size 0, in any one combination: more and the planting is broken


def _normal_scores(values: Mapping[str, float]) -> dict[str, float]:
    ranks = lab._ranks([values[s] for s in sorted(values)])
    n = len(ranks)
    normal = statistics.NormalDist()
    return {s: normal.inv_cdf((r - 0.5) / n) for s, r in zip(sorted(values), ranks)}


def _standardised(values: Mapping[str, float]) -> dict[str, float] | None:
    if len(values) < 2:
        return None
    mean, sd = statistics.fmean(values.values()), statistics.pstdev(values.values())
    return {s: (v - mean) / sd for s, v in values.items()} if sd > 0 else None


def door_frames(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[tuple[str, int], list[tuple[date, dict[str, float]]]]:
    """Per tier and horizon, the map's own decisions with each member's forward return, exactly as the map reads
    them: members of the decision's month, a return only where the coin traded, a decision only with
    :data:`signal_lab.MIN_NAMES` coins. Refuses a market that reaches past the span."""
    latest = lab.last_day(market)
    if latest is not None and latest > span[1]:
        raise ValueError(f"the market reaches {latest}, past the span's last day {span[1]}; cut it first")
    tiers = lab.tier_members(market, span)
    out: dict[tuple[str, int], list[tuple[date, dict[str, float]]]] = {}
    for horizon in lab.HORIZONS:
        days = lab.decisions(span, horizon)
        for tier, monthly in tiers.items():
            rows = []
            for day in days:
                returns = {s: r for s in monthly.get(date(day.year, day.month, 1), ())
                           if (r := lab.forward_return(market, s, day, horizon)) is not None}
                if len(returns) >= lab.MIN_NAMES:
                    rows.append((day, returns))
            out[(tier, horizon)] = rows
    return out


def planted(returns: Mapping[str, float], shape: str, size: float, noise: Mapping[str, float]) -> dict[str, float]:
    """``size`` times the forward return's signal plus the rest in noise: rank shape is the normal score of the
    return's rank, raw shape the return standardised across the coins. Size 0 is noise alone, size 1 the signal."""
    signal = _normal_scores(returns) if shape == "rank" else _standardised(returns)
    if signal is None:
        return {}
    rest = math.sqrt(max(0.0, 1 - size * size))
    return {s: size * signal[s] + rest * noise[s] for s in returns}


def _door_noise(kind: str, seed: int, frames: Sequence[tuple[date, Mapping[str, float]]], tag: str) -> list[dict[str, float]]:
    if kind == "fixed":
        fixed: dict[str, float] = {}
        out = []
        for _, returns in frames:
            for s in sorted(returns):
                if s not in fixed:
                    fixed[s] = random.Random(f"door:fixed:{seed}:{s}").gauss(0.0, 1.0)
            out.append({s: fixed[s] for s in returns})
        return out
    rng = random.Random(f"door:week:{seed}:{tag}")
    return [{s: rng.gauss(0.0, 1.0) for s in sorted(returns)} for _, returns in frames]


def _gross(values: Mapping[str, float], returns: Mapping[str, float]) -> float:
    """What L1's rank weights, long the high side, made on the forward returns: on two units of position."""
    weights = rank_weights(values, long_high=True)
    return sum(w * returns[s] for s, w in weights.items())


def door_size(market: xsb.Market, lines: Mapping[str, Mapping[str, Any]], span: tuple[date, date] = SPAN, *,
              sizes: Sequence[float] = DOOR_SIZES, seeds: int = DOOR_SEEDS,
              frames: Mapping[tuple[str, int], Sequence[tuple[date, Mapping[str, float]]]] | None = None) -> dict[str, Any]:
    """Every planted variable through the map's own cell and both lead rules' lines, on the all-weeks cell: per shape,
    noise, tier, horizon and size, how many seeds each door sees, with what the planted effect is in the map's units
    (mean rank correlation, tercile spread) and in a book's (L1's rank weights before costs, yearly on total position).
    One seed's noise is drawn, read at every shape and size, and dropped before the next."""
    frames = frames if frames is not None else door_frames(market, span)
    rows: list[dict[str, Any]] = []
    for (tier, horizon), decided in sorted(frames.items()):
        ic_line = lines[str(horizon)]["largest_abs_t"]
        spread_line = lines[str(horizon)]["largest_abs_spread_t"]
        per_year = 365.25 / horizon
        for kind in DOOR_NOISE:
            kept = {(shape, size): {"seen": {"ic": 0, "spread": 0, "either": 0, "rule": 0}, "ts": [], "spread_ts": [],
                                    "ics": [], "spreads": [], "grosses": [], "steady": [], "ic_sd": [], "spread_sd": []}
                    for shape in DOOR_SHAPES for size in sizes}
            for k in range(seeds):
                noise = _door_noise(kind, k, decided, f"{tier}:{horizon}")
                for shape in DOOR_SHAPES:
                    for size in sizes:
                        into = kept[(shape, size)]
                        samples, before, rhos, gross = [], None, [], []
                        for position, ((day, returns), draw) in enumerate(zip(decided, noise)):
                            values = planted(returns, shape, size, draw)
                            if len(values) < lab.MIN_NAMES:
                                continue
                            pairs = [(values[s], returns[s]) for s in values]
                            ic = lab.rank_correlation(pairs)
                            if ic is None:
                                continue
                            samples.append((position, ic, lab.tercile_spread(pairs)))
                            gross.append(_gross(values, returns))
                            if before is not None:
                                shared = [(before[s], values[s]) for s in values if s in before]
                                if len(shared) >= lab.MIN_NAMES and (rho := lab.rank_correlation(shared)) is not None:
                                    rhos.append(rho)
                            before = values
                        cell = lab.cell(samples, scenario="all")
                        if cell["too_few"] or cell["t"] is None or cell.get("spread_t") is None:
                            continue
                        persistence = statistics.fmean(rhos) if rhos else None
                        over_ic, over_spread = abs(cell["t"]) > ic_line, abs(cell["spread_t"]) > spread_line
                        seen = into["seen"]
                        seen["ic"] += over_ic
                        seen["spread"] += over_spread
                        seen["either"] += over_ic or over_spread
                        seen["rule"] += over_ic and persistence is not None and persistence >= lab.MIN_PERSISTENCE
                        into["ts"].append(abs(cell["t"]))
                        into["spread_ts"].append(abs(cell["spread_t"]))
                        into["ics"].append(cell["mean_rank_correlation"])
                        into["spreads"].append(cell["tercile_spread_bps"])
                        into["grosses"].append(statistics.fmean(gross) * per_year / bs.POSITION_TOTAL * 100)
                        if persistence is not None:
                            into["steady"].append(persistence)
                        into["ic_sd"].append(statistics.stdev(x[1] for x in samples))
                        into["spread_sd"].append(statistics.stdev(x[2] for x in samples) * 10_000)
                del noise
            for shape in DOOR_SHAPES:
                for size in sizes:
                    into = kept[(shape, size)]
                    n = len(into["ts"])

                    def middle(xs: Sequence[float], places: int = 4) -> float | None:
                        return round(statistics.median(xs), places) if xs else None
                    rows.append({"tier": tier, "horizon_days": horizon, "noise": kind, "shape": shape, "size": size,
                                 "seeds": n, "decisions": len(decided),
                                 **{f"seen_{k}": round(v / n, 3) if n else None for k, v in into["seen"].items()},
                                 "median_abs_t": middle(into["ts"]), "median_abs_spread_t": middle(into["spread_ts"]),
                                 "mean_rank_correlation": round(statistics.fmean(into["ics"]), 5) if n else None,
                                 "tercile_spread_bps": round(statistics.fmean(into["spreads"]), 1) if n else None,
                                 "rank_book_gross_total_position_annual_pct": round(statistics.fmean(into["grosses"]), 2) if n else None,
                                 "median_persistence": middle(into["steady"]),
                                 "median_ic_sd": middle(into["ic_sd"]), "median_spread_sd_bps": middle(into["spread_sd"], 1)})
    return {"lines": {h: {k: lines[h][k] for k in ("largest_abs_t", "largest_abs_spread_t")} for h in map(str, lab.HORIZONS)},
            "sizes": list(sizes), "seeds": seeds, "detected_share": DOOR_DETECTED, "rows": rows,
            "reading": door_reading(rows)}


def door_reading(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Per tier, horizon, noise and shape, each door's bracket: the largest size seen in under :data:`DOOR_DETECTED`
    of the seeds and the smallest seen in that share or more. The false-alarm gate reads size 0."""
    groups: dict[tuple[str, int, str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["tier"], row["horizon_days"], row["noise"], row["shape"]), []).append(row)
    brackets, alarms = [], []
    for (tier, horizon, kind, shape), group in sorted(groups.items()):
        group = sorted(group, key=lambda r: r["size"])
        zero = next((r for r in group if r["size"] == 0), None)
        if zero is not None and zero["seeds"] and zero["seen_either"] * zero["seeds"] > DOOR_FALSE_ALARMS:
            alarms.append([tier, horizon, kind, shape, zero["seen_either"]])
        doors = {}
        for door in ("ic", "spread", "rule"):
            first = next((r for r in group if r[f"seen_{door}"] is not None and r[f"seen_{door}"] >= DOOR_DETECTED), None)
            under = [r for r in group if first is None or r["size"] < first["size"]]
            last = under[-1] if under else None

            def at(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
                return None if row is None else {k: row[k] for k in ("size", f"seen_{door}", "mean_rank_correlation",
                                                                     "tercile_spread_bps", "rank_book_gross_total_position_annual_pct")}
            doors[door] = {"below": at(last), "seen": at(first)}
        brackets.append({"tier": tier, "horizon_days": horizon, "noise": kind, "shape": shape, **doors})
    return {"false_alarms": alarms, "planting_broken": bool(alarms), "brackets": brackets}


# --- round 43 (section 61): a scenario effect, read by the map's scenario cells and by the axis check ------------------

AXIS_POWER_SIZES = (0.0, 0.02, 0.03, 0.04, 0.05, 0.065, 0.08, 0.10, 0.13, 0.16, 0.20)
AXIS_POWER_SEEDS = 100
AXIS_POWER_SHAPES = ("one", "flip")        # the size in the smallest state and 0 elsewhere, or minus it elsewhere
AXIS_POWER_HORIZON = 7                     # the axis check reads the week; the map's 7-day line is one for both tiers
AXIS_POWER_FAMILY = 642                    # the per-variable axis check's family (section 47: 55 variables, six axes)
AXIS_POWER_Q = 0.10
AXIS_POWER_SHARE = 0.8                     # of the seeds: a bracket's upper size is the smallest that reaches it
AXIS_POWER_ALARM_MAX = 12                  # at size 0, seeds with p < 0.05 per axis; more stops (binomial 100 at 5%)
AXIS_POWER_LINE_RECORD = {"7": 4.30}       # the 7-day line of the map (run14, section 56.2): recomputed and compared


def axis_carrier(labels: Sequence[str | None]) -> str | None:
    """The state the planted effect sits in: the axis's smallest by decisions, ties by name. Unlabelled is no state."""
    counts: dict[str, int] = {}
    for label in labels:
        if label is not None:
            counts[label] = counts.get(label, 0) + 1
    return min(counts, key=lambda s: (counts[s], s)) if counts else None


def axis_planted_size(label: str | None, carrier: str | None, shape: str, size: float) -> float:
    if label is None or carrier is None:
        return 0.0
    if label == carrier:
        return size
    return -size if shape == "flip" else 0.0


def split_share(x: Sequence[float | None], groups: Sequence[Sequence[int]]) -> float | None:
    """:func:`signal_lab.separation` for one series given as a list over the decisions and an axis given as each
    state's positions: the share of the variance between the states' means, over the states with
    :data:`signal_lab.MIN_DECISIONS` values. One function for the real axis and every placebo."""
    get = x.__getitem__
    kept = []
    for positions in groups:
        values = [v for v in map(get, positions) if v is not None]
        if len(values) >= lab.MIN_DECISIONS:
            kept.append(values)
    if len(kept) < 2:
        return None
    everything = [v for values in kept for v in values]
    mean, total = statistics.fmean(everything), statistics.pvariance(everything) * len(everything)
    if total <= 0:
        return None
    return sum(len(v) * (statistics.fmean(v) - mean) ** 2 for v in kept) / total


def _split_share_full(get: Callable[[int], float], groups: Sequence[Sequence[int]], whole: tuple[float, float, int]
                      ) -> float | None:
    """:func:`split_share` for a series with a value at every labelled decision, where every state has
    :data:`signal_lab.MIN_DECISIONS` of them: the same number from sums alone (the last state by difference)."""
    total_sum, total_square, n = whole
    centred = total_square - total_sum * total_sum / n
    if centred <= 0:
        return None
    between, rest = 0.0, total_sum
    for positions in groups[:-1]:
        s = sum(map(get, positions))
        between += s * s / len(positions)
        rest -= s
    between += rest * rest / len(groups[-1])
    return (between - total_sum * total_sum / n) / centred


def axis_placebos(real: Sequence[str | None], axis: str, count: int = lab.PLACEBO_AXES_BY_VARIABLE) -> list[list[array]]:
    """The per-variable check's placebos for an axis, as each state's positions: the same seeds and order."""
    states = sorted({s for s in real if s is not None})
    out = []
    for k in range(count):
        shuffled = lab.shuffled_spells(real, f"{lab.SPEC}|axis|{axis}|{k}")
        out.append([array("H", [i for i, s in enumerate(shuffled) if s == state]) for state in states])
    return out


def axis_test(x: Sequence[float | None], real: Sequence[str | None], placebos: Sequence[Sequence[Sequence[int]]],
              *, cut: tuple[frozenset[int], Sequence[Sequence[Sequence[int]]]] | None = None) -> dict[str, Any]:
    """One (series, axis) test as the per-variable check reads it: the separation and the share of placebos at or
    above it. ``cut`` holds the labelled decisions a tier's series has values on and the placebos restricted to
    them: when the series has values exactly there, sums alone give each placebo's number; otherwise every placebo
    goes through :func:`split_share`. A placebo with a thin state goes through it too, so the number is the same."""
    states = sorted({s for s in real if s is not None})
    groups = [[i for i, s in enumerate(real) if s == state] for state in states]
    actual = split_share(x, groups)
    if actual is None:
        return {"separation": None, "p": None, "counted": 0}
    present = frozenset(i for g in groups for i in g if x[i] is not None)
    fast: Sequence[Sequence[Sequence[int]]] | None = None
    if cut is not None and present == cut[0]:
        fast = cut[1]
    elif cut is None and len(present) == sum(len(g) for g in groups):
        fast = placebos
    kept = [[i for i in g if x[i] is not None] for g in groups]
    above = counted = 0
    if fast is not None and all(len(g) >= lab.MIN_DECISIONS for g in kept):
        labelled = [x[i] for g in kept for i in g]
        whole = (sum(labelled), sum(v * v for v in labelled), len(labelled))
        get = x.__getitem__
        actual = _split_share_full(get, kept, whole)
        for placebo in fast:
            if all(len(g) >= lab.MIN_DECISIONS for g in placebo):
                value = _split_share_full(get, placebo, whole)
            else:
                value = split_share(x, placebo)
            if value is not None:
                counted += 1
                above += value >= actual
    else:
        for placebo in placebos:
            value = split_share(x, placebo)
            if value is not None:
                counted += 1
                above += value >= actual
    return {"separation": actual, "p": (1 + above) / (1 + counted) if counted else None, "counted": counted}


def axis_cell_rule(cells: Mapping[str, Mapping[str, Any]], whole: Mapping[str, Any], persistence: float | None,
                   line: float) -> tuple[dict[str, Mapping[str, Any]], set[str], set[str]]:
    """The map's lead rule on one axis's state cells with only its resting clause lifted: |t| over the line, the
    variable keeps its rank week to week, and the cell's sign is its all-weeks cell's. Returns the shown cells, the
    states over the line (|t| alone) and the states that meet the whole rule."""
    shown = {st: c for st, c in cells.items() if not c.get("too_few") and c.get("t") is not None}
    over = {st for st, c in shown.items() if abs(c["t"]) > line}
    steady = persistence is not None and persistence >= lab.MIN_PERSISTENCE
    base = None if whole.get("too_few") else whole.get("mean_rank_correlation")
    rule = {st for st in over if steady and base is not None and (base > 0) == (shown[st]["mean_rank_correlation"] > 0)}
    return shown, over, rule


def axis_power(market: xsb.Market, tier: str, lines: Mapping[str, Mapping[str, Any]], span: tuple[date, date] = SPAN,
               *, sizes: Sequence[float] = AXIS_POWER_SIZES, seeds: int = AXIS_POWER_SEEDS,
               axes: Sequence[str] = lab.AXES, placebos: int = lab.PLACEBO_AXES_BY_VARIABLE,
               frames: Sequence[tuple[date, Mapping[str, float]]] | None = None) -> dict[str, Any]:
    """A variable whose rank correlation with the coming week depends on one axis's state, planted as round 39
    planted (rank shape, round 39's fixed noise), read two ways at each size: by the map's scenario cells of that
    axis under the lead rule with only its resting clause lifted (either state), and by the per-variable axis check
    against its placebos with the family's first threshold."""
    decided = list(frames) if frames is not None else door_frames(market, span)[(tier, AXIS_POWER_HORIZON)]
    days = lab.decisions(span, AXIS_POWER_HORIZON)
    where = {day: i for i, day in enumerate(days)}
    labels = lab.scenario_labels(market, lab.tier_members(market, span)["top30"], days, span)
    line = lines[str(AXIS_POWER_HORIZON)]["largest_abs_t"]
    threshold = AXIS_POWER_Q / AXIS_POWER_FAMILY
    real = {axis: [labels[d].get(axis) for d in days] for axis in axes}
    carriers = {axis: axis_carrier(real[axis]) for axis in axes}
    shams = {axis: axis_placebos(real[axis], axis, placebos) for axis in axes}
    base = {where[day] for day, _ in decided if day in where}       # the decisions this tier's series can have values on
    cuts = {axis: (frozenset(i for i in base if real[axis][i] is not None),
                   [[array("H", [i for i in g if i in base]) for g in placebo] for placebo in shams[axis]])
            for axis in axes}
    kept: dict[tuple[str, str, float], dict[str, list[Any]]] = {}

    def series(noise: Sequence[Mapping[str, float]], axis: str | None, shape: str, size: float) -> dict[str, Any]:
        x: list[float | None] = [None] * len(days)
        samples, before, rhos = [], None, []
        for position, ((day, returns), draw) in enumerate(zip(decided, noise)):
            label = real[axis][where[day]] if axis is not None and day in where else None
            values = planted(returns, "rank", axis_planted_size(label, carriers.get(axis), shape, size), draw)
            if len(values) < lab.MIN_NAMES:
                continue
            pairs = [(values[s], returns[s]) for s in values]
            ic = lab.rank_correlation(pairs)
            if ic is None:
                continue
            if day in where:
                x[where[day]] = ic
            samples.append((position, ic, lab.tercile_spread(pairs), day))
            if before is not None:
                shared = [(before[s], values[s]) for s in values if s in before]
                if len(shared) >= lab.MIN_NAMES and (rho := lab.rank_correlation(shared)) is not None:
                    rhos.append(rho)
            before = values
        return {"x": x, "samples": samples, "persistence": statistics.fmean(rhos) if rhos else None}

    for k in range(seeds):
        noise = _door_noise("fixed", k, decided, f"{tier}:{AXIS_POWER_HORIZON}")
        zero = series(noise, None, "one", 0.0)
        for axis in axes:
            for shape in AXIS_POWER_SHAPES:
                for size in sizes:
                    body = zero if size == 0 else series(noise, axis, shape, size)
                    test = axis_test(body["x"], real[axis], shams[axis], cut=cuts[axis])
                    whole = lab.cell([s[:3] for s in body["samples"]], scenario="all")
                    cells = {}
                    for state in sorted({s for s in real[axis] if s is not None}):
                        part = [s[:3] for s in body["samples"] if s[3] in where and real[axis][where[s[3]]] == state]
                        cells[state] = lab.cell(part, scenario=f"{axis}={state}")
                    shown, over, rule = axis_cell_rule(cells, whole, body["persistence"], line)
                    into = kept.setdefault((axis, shape, size), {"wake": [], "p05": [], "rule": [], "t_alone": [],
                                                                 "carrier_t": [], "carrier_ic": [], "separation": []})
                    into["wake"].append(test["p"] is not None and test["p"] <= threshold)
                    into["p05"].append(test["p"] is not None and test["p"] < 0.05)
                    into["rule"].append(bool(rule))
                    into["t_alone"].append(bool(over))
                    carrier = shown.get(carriers[axis])
                    if carrier is not None:
                        into["carrier_t"].append(abs(carrier["t"]))
                        into["carrier_ic"].append(carrier["mean_rank_correlation"])
                    if test["separation"] is not None:
                        into["separation"].append(test["separation"])
        del noise
    rows = []
    for (axis, shape, size), into in sorted(kept.items()):
        n = len(into["wake"])

        def middle(xs: Sequence[float], places: int = 4) -> float | None:
            return round(statistics.median(xs), places) if xs else None
        rows.append({"axis": axis, "shape": shape, "size": size, "seeds": n, "carrier": carriers[axis],
                     "wake_share": sum(into["wake"]) / n, "p_under_0.05": sum(into["p05"]),
                     "cell_rule_share": sum(into["rule"]) / n, "cell_t_alone_share": sum(into["t_alone"]) / n,
                     "median_carrier_abs_t": middle(into["carrier_t"], 3), "median_carrier_ic": middle(into["carrier_ic"]),
                     "median_separation": middle(into["separation"], 5)})
    states = {axis: {str(s): real[axis].count(s) for s in sorted(set(real[axis]), key=str)} for axis in axes}
    return {"tier": tier, "horizon_days": AXIS_POWER_HORIZON, "line": line, "threshold": threshold,
            "placebos_per_test": placebos, "family": AXIS_POWER_FAMILY, "states": states, "carriers": carriers,
            "decisions": len(days), "decided": len(decided), "rows": rows, "reading": axis_power_reading(rows)}


def axis_power_reading(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The false-alarm gate at size 0, then per axis and shape the two brackets: the smallest size at which
    :data:`AXIS_POWER_SHARE` of the seeds wake the axis, and the smallest at which that share have a scenario cell
    meeting the lead rule (resting clause lifted); with the size under each."""
    alarms = sorted({r["axis"] for r in rows if r["size"] == 0 and r["p_under_0.05"] > AXIS_POWER_ALARM_MAX})
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["axis"], row["shape"]), []).append(row)
    brackets = []
    for (axis, shape), group in sorted(groups.items()):
        group = sorted(group, key=lambda r: r["size"])
        out: dict[str, Any] = {"axis": axis, "shape": shape}
        for key in ("wake_share", "cell_rule_share", "cell_t_alone_share"):
            first = next((r["size"] for r in group if r[key] >= AXIS_POWER_SHARE), None)
            under = [r["size"] for r in group if first is None or r["size"] < first]
            out[key] = {"under": under[-1] if under else None, "at_or_over": first}
        axis_at, cell_at = out["wake_share"]["at_or_over"], out["cell_rule_share"]["at_or_over"]
        out["order"] = ("neither" if axis_at is None and cell_at is None else "cells_only" if axis_at is None
                        else "axis_only" if cell_at is None else "axis_first" if axis_at < cell_at
                        else "same" if axis_at == cell_at else "cells_first")
        brackets.append(out)
    return {"false_alarm_axes": alarms, "stop": bool(alarms), "brackets": None if alarms else brackets}


# --- ranks 101 and after, read by the map and by the tier sweep (round 40, section 57) --------------------------------

LOWER_NAME = lab.LOWER_TIER_NAME           # H-R1's tier as coded: LowerTier's held coins, per decision day
LOWER_COVERAGE = 0.8                       # of what a null book ranks: a variable under it on this tier is not read
LOWER_GATE_RECORD = "skip_day_return"      # H-R1's variable, long its low side: the gate's book


def lower_out() -> dict[str, str]:
    """Every registered variable no book and no lead is taken from on this tier, with the record that says so. The
    map and the sweep read this one list (``signal_lab.SPREAD_NO_BOOK``)."""
    return {name: reason for name in lab.variables() if (reason := lab.no_book(name, LOWER_NAME))}


def lower_names() -> dict[str, tuple[str, lab.Variable]]:
    out = lower_out()
    return {name: body for name, body in lab.variables().items() if name not in out}


def lower_refused_groups() -> set[str]:
    """The groups every variable of which is struck on this tier: they are not loaded, mapped or swept there."""
    groups: dict[str, list[str]] = {}
    for name, (group, _) in lab.variables().items():
        groups.setdefault(group, []).append(name)
    out = lower_out()
    return {group for group, names in groups.items() if all(n in out for n in names)}


def lower_sweep_tier(market: xsb.Market, span: tuple[date, date] = SPAN) -> TierSweep:
    tier = LowerTier(market, span)
    return TierSweep(market, span, members=lambda day: tier.at(day)[0], name=LOWER_NAME)


def lower_gate(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """H-R1's book through the tier sweep's code on this round's tier, over the whole span as H-R1 was read: it must
    give H-R1's record."""
    return _whole_span(lower_sweep_tier(market, span), skip_day_return, -1, span)


def _next_month(day: date) -> date:
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def lower_coverage(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]],
                   span: tuple[date, date] = SPAN, *, tier: TierSweep | None = None) -> dict[str, Any]:
    """Per variable, on its own span: the share of what a null book ranks (members with a bar that day) that has a
    value, overall and on the coins that are not among the first :data:`LOWER_TIER_FROM` the next month. A file
    fetched for a higher tier's member months covers a coin of this tier mostly when it is about to join that tier;
    the second share sees that. Under :data:`LOWER_COVERAGE` on either, the variable is not read on this tier."""
    tier = tier or lower_sweep_tier(market, span)
    ranked = xsb.universes(market, top_n=LOWER_TIER_FROM,
                           start=date(span[0].year, span[0].month, 1) - timedelta(days=1), end=span[1])
    top = {date(m.year, m.month, 1): set(v) for m, v in ranked.items()}
    out: dict[str, Any] = {}
    for name, (group, read) in names.items():
        start = tier.start(read)
        cells = valued = rest = rest_valued = 0
        for day in tier.days:
            if start is None or day < start - timedelta(days=7):
                continue
            following = top.get(_next_month(day))
            for symbol in tier.members(day):
                if day not in market.bars[symbol]:
                    continue
                has = read(market, symbol, day) is not None
                cells, valued = cells + 1, valued + has
                if following is not None and symbol not in following:
                    rest, rest_valued = rest + 1, rest_valued + has
        share = valued / cells if cells else None
        share_rest = rest_valued / rest if rest else None
        stop = None
        if share is None or share < LOWER_COVERAGE:
            stop = f"has a value on {share if share is None else round(share, 3)} of what a null book ranks, under {LOWER_COVERAGE}"
        elif share_rest is None or share_rest < LOWER_COVERAGE:
            stop = (f"has a value on {share_rest if share_rest is None else round(share_rest, 3)} of the coins not in the "
                    f"first {LOWER_TIER_FROM} the next month, under {LOWER_COVERAGE}")
        out[name] = {"group": group, "start": None if start is None else start.isoformat(), "cells": cells,
                     "share": None if share is None else round(share, 4), "cells_not_top_next_month": rest,
                     "share_not_top_next_month": None if share_rest is None else round(share_rest, 4), "stop": stop}
    return out


def lower_tier_counts(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]],
                      span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """What the map and the sweep would stand on there, with nothing earned after a decision in it: coverage and its
    stop, the sweep's counts, and per book the decisions ranked before each of :data:`LATER_YEARS` (the later-years
    rule names a side from them)."""
    tier = lower_sweep_tier(market, span)
    coverage = lower_coverage(market, names, span, tier=tier)
    sweep = tier_sweep_counts(market, names, span, tier=tier)
    for name, (_, read) in names.items():
        before = {str(y): 0 for y in LATER_YEARS}
        for day in tier.ic_days:
            if sum(1 for s in tier.members(day) if read(market, s, day) is not None) >= lab.MIN_NAMES:
                for y in LATER_YEARS:
                    before[str(y)] += day.year < y
        sweep["books"][name]["ranked_decisions_before"] = before
    held = unfunded = 0
    lower = LowerTier(market, span)
    for day in tier.days:
        h, u = lower.at(day)
        held, unfunded = held + len(h), unfunded + len(u)
    return {"coverage": coverage, "coverage_floor": LOWER_COVERAGE, "sweep": sweep,
            "unfunded_share": round(unfunded / (held + unfunded), 4) if held + unfunded else None,
            "returns_computed": False}


def tier_later(tier: TierSweep, read: lab.Variable, months: Sequence[str], *, every: int = 1) -> dict[str, Any]:
    """Rung 2(b) for a sweep's book (section 55.5, in code from round 40): each of :data:`LATER_YEARS` is read on the
    side the book's rank correlations before that year name. A year with fewer than :data:`lab.MIN_DECISIONS` of them
    names no side and counts as zero, as a year with no book did for H-R1; it is never left out."""
    ics = tier.ics(read)
    rows = {way: tier.monthly_rows(read, way, every=every) for way in (1, -1)}
    years: dict[str, float] = {}
    sides: dict[str, Any] = {}
    for year in LATER_YEARS:
        before = [ic for day, ic in ics.items() if day.year < year]
        if len(before) < lab.MIN_DECISIONS:
            years[str(year)] = 0.0
            sides[str(year)] = {"decisions_before": len(before), "long": None}
            continue
        mean = statistics.fmean(before)
        way = 1 if mean > 0 else -1
        years[str(year)] = round(sum(rows[way].get(m, {}).get("net", 0.0) for m in months if m[:4] == str(year))
                                 * 100 / bs.POSITION_TOTAL, 2)
        sides[str(year)] = {"decisions_before": len(before), "mean_rank_correlation_before": round(mean, 4),
                            "long": "high" if way > 0 else "low"}
    return {**later_years(years), "sides": sides}


def lower_sweep(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]],
                span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Round 36's sweep on this tier: a variable under the coverage floor is named and not built; a book that clears
    the entry rule is also read by :func:`tier_later`."""
    tier = lower_sweep_tier(market, span)
    coverage = lower_coverage(market, names, span, tier=tier)
    kept = {n: v for n, v in names.items() if not coverage[n]["stop"]}
    books = tier_sweep(market, kept, span, tier=tier)
    for name, (group, _) in names.items():
        if name not in kept:
            books[name] = {"group": group, "skipped": coverage[name]["stop"]}
    for name, body in books.items():
        if body.get("clears_entry"):
            body["later_years"] = tier_later(tier, names[name][1], tier.months(date.fromisoformat(body["start"])))
    return books


def lower_sweep_reading(books: Mapping[str, Mapping[str, Any]], null: Mapping[str, Mapping[str, Any]],
                        *, q: float = 0.10) -> dict[str, Any]:
    """Round 36's family reading, then the later-years rule: a lead survives Benjamini-Hochberg, clears the entry
    rule AND passes :func:`tier_later`. A book that does the first two only is named, closed at rung 2(b)."""
    reading = tier_sweep_reading(books, null, q=q)
    before = reading["leads"]
    leads = [name for name in before if books[name].get("later_years", {}).get("passes")]
    return {**reading, "leads_before_later_years": before, "leads": leads,
            "closed_at_later_years": [name for name in before if name not in leads]}


# Round 70 (section 88): round 69's map lead on the two upper tiers, the side its cells name (7-day, all weeks).
HOURLY_LEADS = {"price_delay_30": {"long": "low", "horizon_days": 7}}
HOURLY_OVERLAP_UNLOADED = frozenset({"positioning", "depth", "spot", "premium", "spot_flow", "hourly"})


def hourly_overlap_books(tier: str) -> list[str]:
    """The books the record strikes on ``tier`` that the overlap's market holds values for: the nine struck on every
    tier on the top tier; on ranks 31 to 100 the tier sweep's list and the map's strikes together (section 88)."""
    registered = lab.variables()
    names = {n for n in registered if lab.no_book(n, tier)}
    if tier == TIER_SWEEP_TIER:
        names |= set(TIER_SWEEP_OUT)
    return sorted(n for n in names if registered[n][0] not in HOURLY_OVERLAP_UNLOADED)


def hourly_lead_overlap(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Weights only, no return (section 88): each hourly lead's book on each upper tier, on its cell's side, beside
    every book the record strikes there (built high), as that tier's sweep builds books (the top tier's L9T over the
    month's top 30; ranks 31 to 100 through :class:`TierSweep`). Per comparison the cosine of the two books' coin
    weights at every weekly decision where both stand, hedge left out; a median whose size reaches
    :data:`LOWER_OVERLAP_CLOSE` re-builds that book, and the lead is closed on that tier."""
    registered = lab.variables()
    monthly = monthly_members(market, span)
    mid = TierSweep(market, span)
    days = sundays(span)
    builders = {
        "top30": lambda read, way: (lambda day: BOOKS[SWEEP_LOGIC](read, lambda _d: way)(
            market, monthly.get(date(day.year, day.month, 1), ()), day, bs.CADENCE, seed=None)),
        TIER_SWEEP_TIER: lambda read, way: (lambda day: mid.weigher(read, way)(market, (), day, bs.CADENCE)),
    }
    out: dict[str, Any] = {}
    for lead, spec in HOURLY_LEADS.items():
        way = 1 if spec["long"] == "high" else -1
        tiers: dict[str, Any] = {}
        for tier, build in builders.items():
            mine = build(registered[lead][1], way)
            others = {n: build(registered[n][1], 1) for n in hourly_overlap_books(tier)}
            values: dict[str, list[float]] = {n: [] for n in others}
            for day in days:
                weights = {s: w for s, w in mine(day).items() if s != HEDGE}
                if not weights:
                    continue
                for name, other in others.items():
                    theirs = {s: w for s, w in other(day).items() if s != HEDGE}
                    if (value := _cosine(weights, theirs)) is not None:
                        values[name].append(value)
            rows = {}
            for name, v in values.items():
                v = sorted(v)
                median = statistics.median(v) if v else None
                rows[name] = {"decisions": len(v), "median_cosine": None if median is None else round(median, 4),
                              "quartiles": [round(v[len(v) // 4], 4), round(v[(3 * len(v)) // 4], 4)] if v else None,
                              "closes": median is not None and abs(median) >= LOWER_OVERLAP_CLOSE}
            tiers[tier] = {"beside": rows, "closed_by": sorted(n for n, r in rows.items() if r["closes"])}
        out[lead] = {**spec, "tiers": tiers}
    return {"threshold": LOWER_OVERLAP_CLOSE, "compared": {t: hourly_overlap_books(t) for t in ("top30", TIER_SWEEP_TIER)},
            "leads": out, "returns_computed": False}


# --- H-P1 (round 71, section 89; Thomas 2026-11-19 "올림"): the price-delay lead as one book --------------------
# The lead is the map's 7-day cell on both upper tiers, low side. The ranks 31-100 weekly book was read by the tier
# sweep (section 87.5); the one book of the lead's horizon never read for this variable is the top tier's weekly
# book: L9T over the month's top 30, held weekly, the engine's costs, round 64's weekly null beside it.
HP1 = {"variable": "price_delay_30", "long": "low", "tier": "top30", "logic": SWEEP_LOGIC, "accounting": "held"}
HP1_GATE_KEYS = ("long", "mean_rank_correlation", "annual_sharpe", "total_position_annual_pct", "clears_entry",
                 "negative_years", "funding_pct", "decisions_ranked")
HP1_MIN_DECISIONS_LATER_YEAR = 40          # of about 52 weekly decisions with a book, in each of 2022-2024


def hp1_gate(market: xsb.Market, recorded: Mapping[str, Any], span: tuple[date, date] = SPAN) -> list[str]:
    """The four-week sweep row of the variable built again by the same code must equal round 69's recorded row on
    :data:`HP1_GATE_KEYS`; the keys that differ, empty when it does."""
    name = HP1["variable"]
    again = sweep(market, {name: lab.variables()[name]}, span, accounting=SWEEP_ACCOUNTING)[name]
    return [k for k in HP1_GATE_KEYS if again.get(k) != recorded.get(k)]


def hp1_counts(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Weights only: per year the weekly decisions and those where the book stands; the stop when one of
    :data:`LATER_YEARS` has fewer than :data:`HP1_MIN_DECISIONS_LATER_YEAR`."""
    read = lab.variables()[HP1["variable"]][1]
    own = BOOKS[SWEEP_LOGIC](read, lambda _d: -1)
    monthly = monthly_members(market, span)
    years: dict[str, list[int]] = {}
    for day in sundays(span):
        if not span[0] <= day <= span[1]:
            continue
        row = years.setdefault(str(day.year), [0, 0])
        row[0] += 1
        row[1] += bool({s for s in own(market, monthly.get(date(day.year, day.month, 1), ()), day, bs.CADENCE, seed=None)
                        if s != HEDGE})
    short = [y for y in map(str, LATER_YEARS) if years.get(y, [0, 0])[1] < HP1_MIN_DECISIONS_LATER_YEAR]
    return {"years": {y: {"decisions": v[0], "with_a_book": v[1]} for y, v in sorted(years.items())},
            "stop": bool(short), "short_years": short}


def hp1(market: xsb.Market, null_books: Mapping[str, Mapping[str, Any]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """H-P1's four conditions, all to pass: 2(a) the entry rule over the 60 months (months without a book count as
    zero); 2(b) 2022-2024 each read on the side the weekly rank correlations before it name (:func:`later_years`);
    2(c) p < 0.05 beside round 64's 600 weekly null books (each on its own mean correlation's side, as the sweep
    picks); 3 the stability rule."""
    read = lab.variables()[HP1["variable"]][1]
    simulate = ACCOUNTING[HP1["accounting"]]
    reports = {way: measure(market, BOOKS[SWEEP_LOGIC](read, lambda _d, way=way: way), span, simulate=simulate)
               for way in (1, -1)}
    own = reports[-1 if HP1["long"] == "low" else 1]
    ics = decision_ics(market, read, monthly_members(market, span), span)
    years: dict[str, float] = {}
    sides: dict[str, Any] = {}
    for year in LATER_YEARS:
        before = [ic for day, ic in ics.items() if day.year < year]
        if len(before) < lab.MIN_DECISIONS:
            years[str(year)], sides[str(year)] = 0.0, {"decisions_before": len(before), "long": None}
            continue
        mean = statistics.fmean(before)
        way = 1 if mean > 0 else -1
        years[str(year)] = reports[way]["years_total_position_pct"].get(str(year), 0.0)
        sides[str(year)] = {"decisions_before": len(before), "mean_rank_correlation_before": round(mean, 4),
                            "long": "high" if way > 0 else "low"}
    rungs = {"2a_entry": bool(own["clears_entry"]),
             "2b_later_years": {**later_years(years), "sides": sides},
             "2c_beside_null_books": beside_nulls(own["annual_sharpe"], [v.get("annual_sharpe") for v in null_books.values()]),
             "3_stability": own["stability"]}
    passes = rungs["2a_entry"] and rungs["2b_later_years"]["passes"] and rungs["2c_beside_null_books"]["passes"] \
        and rungs["3_stability"]["passes"]
    return {"hypothesis": "H-P1", **HP1, "book": {k: own[k] for k in ("annual_sharpe", "total_position_annual_pct", "sum_pct",
                                                                    "months", "cost_pct", "funding_pct",
                                                                    "years_total_position_pct")},
            "mean_rank_correlation": round(statistics.fmean(ics.values()), 4) if ics else None,
            "rungs": rungs, "passes": passes, "reading": "candidate" if passes else "closed"}


# Round 41 (section 58): round 40's two map leads, each with the side its cell names. Nothing here is a variant.
LOWER_LEADS = {"residual_momentum_30": {"long": "low", "horizon_days": 7, "group": "price_volume"},
               "listing_age": {"long": "high", "horizon_days": 28, "group": "coin_character"}}
LOWER_OVERLAP_UNLOADED = frozenset({"positioning", "depth"})   # round 41 loaded neither (section 58.2)
LOWER_OVERLAP_CLOSE = 0.5                  # |median cosine| with a struck or closed book at which a lead re-builds it


def lower_lead_overlap(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Weights only, no return: each lead's book (L22 on this tier, its cell's side) beside every book the record
    strikes on this tier that has values here, and H-R1's closed book. Per comparison, the cosine of the two books'
    coin weights at each weekly decision where both stand; a lead whose median's size reaches
    :data:`LOWER_OVERLAP_CLOSE` against any of them re-builds that book and is closed."""
    tier = lower_sweep_tier(market, span)
    registered = lab.variables()
    refused = lower_refused_groups() | LOWER_OVERLAP_UNLOADED
    others: dict[str, Callable[..., dict[str, float]]] = {
        name: tier.weigher(registered[name][1], 1) for name in sorted(lower_out()) if registered[name][0] not in refused}
    others["H-R1"] = tier.weigher(skip_day_return, -1)
    out: dict[str, Any] = {}
    for lead, spec in LOWER_LEADS.items():
        rows = _beside(market, tier, tier.weigher(registered[lead][1], 1 if spec["long"] == "high" else -1), others)
        out[lead] = {**spec, "beside": rows, "closed_by": sorted(n for n, r in rows.items() if r["closes"])}
    return {"threshold": LOWER_OVERLAP_CLOSE, "compared": sorted(others), "leads": out, "returns_computed": False}


def _beside(market: xsb.Market, tier: TierSweep, mine: Callable[..., dict[str, float]],
            others: Mapping[str, Callable[..., dict[str, float]]]) -> dict[str, dict[str, Any]]:
    """Per other book, the cosine of the two books' coin weights at every weekly decision where both stand: the
    median, the quartiles and whether the median's size reaches :data:`LOWER_OVERLAP_CLOSE`. Weights only."""
    values: dict[str, list[float]] = {name: [] for name in others}
    for day in tier.days:
        weights = mine(market, (), day, bs.CADENCE)
        if not weights:
            continue
        for name, build in others.items():
            if (value := _cosine(weights, build(market, (), day, bs.CADENCE))) is not None:
                values[name].append(value)
    rows = {}
    for name, v in values.items():
        v = sorted(v)
        median = statistics.median(v) if v else None
        rows[name] = {"decisions": len(v), "median_cosine": None if median is None else round(median, 4),
                      "quartiles": [round(v[len(v) // 4], 4), round(v[(3 * len(v)) // 4], 4)] if v else None,
                      "closes": median is not None and abs(median) >= LOWER_OVERLAP_CLOSE}
    return rows


# Section 99: R1 on ranks 101+, before any map or book. Round 45's sealed files carry this tier's positioning now,
# so only depth (no files, D11) stays unloaded; the two struck positioning books are compared too.
R1_LOWER_UNLOADED = frozenset({"depth"})


def r1_lower_overlap(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Section 99's door: R1's book on this tier (L22, either side: the size of a cosine does not depend on it)
    beside every book the record strikes here that has values, and H-R1's closed book. A median of size
    :data:`LOWER_OVERLAP_CLOSE` or more against any of them closes R1 here (section 97.4). Reads no return."""
    tier = lower_sweep_tier(market, span)
    registered = lab.variables()
    refused = lower_refused_groups() | R1_LOWER_UNLOADED
    others: dict[str, Callable[..., dict[str, float]]] = {
        name: tier.weigher(registered[name][1], 1) for name in sorted(lower_out()) if registered[name][0] not in refused}
    others["H-R1"] = tier.weigher(skip_day_return, -1)
    rows = _beside(market, tier, tier.weigher(lab.OI_TURNOVER, 1), others)
    closed = sorted(n for n, r in rows.items() if r["closes"])
    return {"candidate": lab.R1, "threshold": LOWER_OVERLAP_CLOSE, "compared": sorted(others), "beside": rows,
            "closed_by": closed, "passes": bool(rows) and all(r["decisions"] > 0 for r in rows.values()) and not closed,
            "returns_computed": False}


# --- H-A1: listing age on ranks 101+, held four weeks (round 41's D12, section 59) ----------------------------------------

HA1_VARIABLE = "listing_age"
HA1_WAY = 1                                # long the older coins: the side round 40's 28-day cell names (fitted on this span)
HA1_EVERY = 4                              # weeks a decision is held: the map's 28-day decisions exactly (HOLD_ANCHOR)
HA1_HORIZON = 28
HA1_NULLS = 600
HA1_MIN_ACTIVE = 10                        # of the thirteen four-week decisions in each of LATER_YEARS, or nothing is measured


def tie_mean(weights: Mapping[str, float], values: Mapping[str, float]) -> dict[str, float]:
    """``weights`` with every coin that shares its value with another given the mean weight of that group: L1 puts
    tied coins in name order, and this twin has no name in it. Sums are unchanged."""
    groups: dict[float, list[str]] = {}
    for s in weights:
        groups.setdefault(values[s], []).append(s)
    out = dict(weights)
    for members in groups.values():
        if len(members) > 1:
            mean = statistics.fmean(weights[s] for s in members)
            out.update({s: mean for s in members})
    return out


def ha1_twin(tier: TierSweep, read: lab.Variable, way: int) -> Callable[..., dict[str, float]]:
    """The H-A1 book with tied coins sharing their group's mean weight (no name order)."""
    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        values = {s: v for s in tier.members(day) if (v := read(market, s, day)) is not None}
        return tie_mean(rank_weights(values, long_high=way > 0), values)
    return weights


def ha1_days(tier: TierSweep) -> list[date]:
    return [d for d in tier.days if is_decision(bs.CADENCE, d, HA1_EVERY)]


def ics_at(tier: TierSweep, read: lab.Variable, horizon: int) -> dict[date, float]:
    """The variable's rank correlation with the ``horizon``-day return at the map's decisions for that horizon."""
    out = {}
    for day in lab.decisions(tier.span, horizon):
        pairs = [(v, f) for s in tier.members(day)
                 if (v := read(tier.market, s, day)) is not None
                 and (f := lab.forward_return(tier.market, s, day, horizon)) is not None]
        if len(pairs) >= lab.MIN_NAMES and (ic := lab.rank_correlation(pairs)) is not None:
            out[day] = ic
    return out


def ha1_counts(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """What H-A1 stands on, with no return: four-week decisions with a book per year, the tied share, the share of
    the long side tied coins carry, how close the book is to its no-name twin, funding coverage and turnover beside
    the null books. Stops when a later year has fewer than :data:`HA1_MIN_ACTIVE` decisions with a book."""
    tier = lower_sweep_tier(market, span)
    read = lab.variables()[HA1_VARIABLE][1]
    mine, twin = tier.weigher(read, HA1_WAY), ha1_twin(tier, read, HA1_WAY)
    years: dict[str, dict[str, list[float]]] = {}
    for day in ha1_days(tier):
        values = {s: v for s in tier.members(day) if (v := read(market, s, day)) is not None}
        w = mine(market, (), day, bs.CADENCE)
        row = years.setdefault(str(day.year), {"decisions": [], "with_book": [], "tied": [], "long_tied": [],
                                               "twin_cosine": [], "unfunded": []})
        row["decisions"].append(1)
        if not w:
            continue
        seen: dict[float, int] = {}
        for v in values.values():
            seen[v] = seen.get(v, 0) + 1
        tied = {s for s, v in values.items() if seen[v] > 1}
        longs = {s: x for s, x in w.items() if x > 0}
        row["with_book"].append(1)
        row["tied"].append(len(tied) / len(values))
        row["long_tied"].append(sum(x for s, x in longs.items() if s in tied) / sum(longs.values()))
        if (c := _cosine(w, twin(market, (), day, bs.CADENCE))) is not None:
            row["twin_cosine"].append(c)
        row["unfunded"].append(sum(1 for s in w if market.funding_day(s) is None) / len(w))
    by_year = {y: {"decisions": len(r["decisions"]), "decisions_with_a_book": len(r["with_book"]),
                   "tied_share_mean": round(statistics.fmean(r["tied"]), 4) if r["tied"] else None,
                   "long_weight_on_tied_mean": round(statistics.fmean(r["long_tied"]), 4) if r["long_tied"] else None,
                   "twin_cosine_median": round(statistics.median(r["twin_cosine"]), 4) if r["twin_cosine"] else None,
                   "unfunded_share_mean": round(statistics.fmean(r["unfunded"]), 4) if r["unfunded"] else None}
               for y, r in sorted(years.items())}

    def turnover(weigher: Callable[..., dict[str, float]]) -> float | None:
        moves, before = [], None
        for day in ha1_days(tier):
            now = weigher(market, (), day, bs.CADENCE)
            if before and now:
                moves.append(sum(abs(now.get(s, 0.0) - before.get(s, 0.0)) for s in set(now) | set(before)) / 2)
            before = now
        return round(statistics.fmean(moves), 4) if moves else None
    own = turnover(mine)
    nulls = [t for t in (turnover(tier.weigher(tier.fixed(f"turnover:{k}"), 1)) for k in range(TIER_SWEEP_TURNOVER_NULLS))
             if t is not None]
    beside = round(statistics.fmean(nulls), 4) if nulls else None
    thin = [str(y) for y in LATER_YEARS if by_year.get(str(y), {}).get("decisions_with_a_book", 0) < HA1_MIN_ACTIVE]
    return {"by_year": by_year, "turnover": own, "null_turnover_mean": beside,
            "turnover_beside_null": round(own / beside, 3) if own is not None and beside else None,
            "stop": [f"fewer than {HA1_MIN_ACTIVE} four-week decisions with a book in {', '.join(thin)}"] if thin else [],
            "returns_computed": False}


def ha1_reading(tier: TierSweep, rows: Mapping[str, Mapping[str, float]], span: tuple[date, date]) -> dict[str, Any]:
    """A book's monthly rows over the whole span, a month with no book counting as zero (H-R1's rule on this tier)."""
    months = bs._complete_months(span[0], span[1])
    report = tier_reading(rows, months)
    years = {str(y): round(sum(r["net"] for m, r in rows.items() if m[:4] == str(y)) * 100 / bs.POSITION_TOTAL, 2)
             for y in range(span[0].year, span[1].year + 1)}
    cost = round(sum(r["cost"] for r in rows.values()) * 100, 2)
    funding = round(sum(r["funding"] for r in rows.values()) * 100, 2)
    return {**report, "years_total_position_pct": years, "cost_pct": cost, "funding_pct": funding,
            "price_pct": round(report["sum_pct"] + cost - funding, 2), "months_list": months}


def ha1_passes(rungs: Mapping[str, Any]) -> bool:
    """All four rungs and the no-name twin's entry rule: a book that clears only in name order is not H-A1."""
    return bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"] and rungs["2c_beside_null_books"]["passes"]
                and rungs["3_stability"]["passes"] and rungs["no_name_twin_entry"])


def ha1_run(market: xsb.Market, span: tuple[date, date] = SPAN, *, nulls: int = HA1_NULLS) -> dict[str, Any]:
    """H-A1 through rung 2's three conditions, rung 3 and the no-name twin. Refused when the counts say stop."""
    counts = ha1_counts(market, span)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    tier = lower_sweep_tier(market, span)
    read = lab.variables()[HA1_VARIABLE][1]
    report = ha1_reading(tier, tier.monthly_rows(read, HA1_WAY, every=HA1_EVERY), span)
    months = report.pop("months_list")
    twin = ha1_reading(tier, tier.monthly_rows(read, HA1_WAY, every=HA1_EVERY, weigher=ha1_twin(tier, read, HA1_WAY)), span)
    twin.pop("months_list")
    null_sharpes, null_sides = [], {"high": 0, "low": 0}
    for k in range(nulls):
        fixed = tier.fixed(f"ha1:{k}")
        ics = ics_at(tier, fixed, HA1_HORIZON)
        way = 1 if ics and statistics.fmean(ics.values()) > 0 else -1
        null_sides["high" if way > 0 else "low"] += 1
        null_sharpes.append(ha1_reading(tier, tier.monthly_rows(fixed, way, every=HA1_EVERY), span)["annual_sharpe"])
    own_ics = ics_at(tier, read, HA1_HORIZON)
    rungs = {"2a_entry": report["clears_entry"],
             "2b_later_years": tier_later(tier, read, months, every=HA1_EVERY),
             "2c_beside_null_books": beside_nulls(report["annual_sharpe"], null_sharpes),
             "3_stability": stability(report["years_total_position_pct"]),
             "no_name_twin_entry": twin["clears_entry"]}
    passes = ha1_passes(rungs)
    return {**report, "hypothesis": "H-A1", "logic": "L23", "counts": counts, "rungs": rungs, "passes": passes,
            "twin": twin, "null_sides": null_sides,
            "own_28_day_ics": {"decisions": len(own_ics),
                               "mean": round(statistics.fmean(own_ics.values()), 4) if own_ics else None},
            "fixed_side_years_unread": {y: report["years_total_position_pct"].get(y) for y in map(str, LATER_YEARS)},
            "reading": "passes" if passes else "closed"}


# --- round 42 (section 60): the sweep's sensitivity. Planted variables only; no real variable is read ------------------

SENS_SIZES = (0.0, 0.02, 0.03, 0.04, 0.05, 0.065, 0.08, 0.10, 0.13, 0.16, 0.20)
SENS_SEEDS = 100
SENS_Q = 0.10                              # the sweeps' Benjamini-Hochberg q
SENS_SHARE = 0.80                          # of the seeds: the bracket's upper size is the smallest that reaches it
SENS_TURNOVER_SEEDS = 5                    # seeds per size whose turnover is printed
SENS_NULL_CHECK = 5                        # stored null books recomputed in the run: they must match the file
SENS_FALSE_ALARM = (1, 10)                 # at size 0, seeds with p < 0.05 must lie in this range (binomial 100 at 5%)
# The two registered sweeps, as they were read: the family size N (Benjamini-Hochberg's first threshold is q / N) and
# the months most of their books stood on (§56.3; §57.10). Fixed here so that no file of real rows is opened.
SENS_FAMILIES: dict[str, dict[str, Any]] = {
    "mid": {"tier": TIER_SWEEP_TIER, "books": 36, "start": date(2021, 1, 1), "later_years": False,
            "record": "round 36 (section 52): 36 books, 29 of them over 48 months from 2021-01"},
    "lower": {"tier": LOWER_NAME, "books": 24, "start": date(2021, 9, 1), "later_years": True,
              "record": "round 40 (section 57): 24 books, each over 40 months from 2021-09; the later-years rule"},
}


def sens_tier(market: xsb.Market, family: str, span: tuple[date, date] = SPAN) -> TierSweep:
    return lower_sweep_tier(market, span) if family == "lower" else TierSweep(market, span)


def sens_planted(tier: TierSweep, rho: float, seed: int) -> lab.Variable:
    """A variable whose rank correlation with the coming week is set: ``rho`` times the normal score of the coin's
    next-week return among the tier's members (round 39's rank shape, :func:`_normal_scores`; 0 for a coin with
    none), plus noise drawn once per coin. It reads the future by construction, so it is never registered and never
    stands beside a real variable."""
    scores: dict[date, dict[str, float]] = {}
    noise: dict[str, float] = {}
    keep = math.sqrt(1.0 - rho * rho)

    def read(market: xsb.Market, symbol: str, day: date) -> float | None:
        if day not in (market.bars.get(symbol) or {}):
            return None
        if day not in scores:
            forward = tier.forward(day)
            scores[day] = _normal_scores(forward) if rho and forward else {}
        if symbol not in noise:
            noise[symbol] = random.Random(f"plant:{seed}:{symbol}").gauss(0.0, 1.0)
        return rho * scores[day].get(symbol, 0.0) + keep * noise[symbol]
    return read


def sens_book(tier: TierSweep, read: lab.Variable, start: date, *, later: bool) -> dict[str, Any]:
    """A planted variable through the sweep's own path, read on the family's months: the side its own rank
    correlation names over those months, the weekly held book, the entry rule, and (``later``) rung 2(b)."""
    months = tier.months(start)
    ics = tier.ics(read)
    way, mean = tier_side(ics, start)
    rows = tier.monthly_rows(read, way)
    report = tier_reading(rows, months)
    cost, funding = (sum(rows.get(m, {}).get(k, 0.0) for m in months) * 100 for k in ("cost", "funding"))
    body = {"start": start.isoformat(), "own_start": (own := tier.start(read)) and own.isoformat(),
            "long": "high" if way > 0 else "low", "mean_rank_correlation": None if mean is None else round(mean, 4),
            **report, "cost_pct": round(cost, 2), "funding_pct": round(funding, 2),
            "before_cost_annual_pct": bs.total_position_annual_pct(round(report["sum_pct"] + cost, 2), report["months"]),
            "cost_annual_pct": bs.total_position_annual_pct(round(cost, 2), report["months"])}
    if later and report["clears_entry"]:
        body["later_years"] = tier_later(tier, read, months)
    return body


def _null_sharpes(null: Mapping[str, Mapping[str, Any]], start: str, months: int) -> list[float]:
    """The null books cut to a book's months, each long the side its own rank correlation names from ``start``:
    the rule :func:`tier_sweep_reading` applies, sorted."""
    first = date.fromisoformat(start)
    values = []
    for body in null.values():
        way, mean = tier_side({date.fromisoformat(d): ic for d, ic in body["ics"].items()}, first)
        if mean is None:
            continue
        side = body["high" if way > 0 else "low"]
        kept = sorted(m for m in side if m >= start[:7])[:months]
        sharpe = tier_reading({m: {"net": side[m]} for m in kept}, kept)["annual_sharpe"]
        if sharpe is not None and len(kept) == months:
            values.append(sharpe)
    return sorted(values)


def sens_null_check(tier: TierSweep, null: Mapping[str, Mapping[str, Any]], *, books: int = SENS_NULL_CHECK) -> list[str]:
    """The first stored null books recomputed in this run; the names of those that differ (empty: the file holds)."""
    differ = []
    for k in range(books):
        read = tier.fixed(f"tier:{k}")
        again = {"ics": {d.isoformat(): round(ic, 6) for d, ic in tier.ics(read).items()},
                 **{side: {m: round(row["net"], 8) for m, row in tier.monthly_rows(read, way).items()}
                    for side, way in (("high", 1), ("low", -1))}}
        if again != null.get(f"tier:{k}"):
            differ.append(f"tier:{k}")
    return differ


def sens_lead(book: Mapping[str, Any], p: float, family: Mapping[str, Any], *, q: float = SENS_Q) -> bool:
    """The sweep's lead rule for one book alone in its family: Benjamini-Hochberg's first threshold q / N, the entry
    rule, and on a tier that reads it the later-years rule."""
    return (p <= q / family["books"] and bool(book.get("clears_entry"))
            and (not family["later_years"] or bool(book.get("later_years", {}).get("passes"))))


def sens_bracket(shares: Mapping[float, float], *, share: float = SENS_SHARE) -> dict[str, float | None]:
    """The largest size under ``share`` below the smallest size at or over it."""
    sizes = sorted(shares)
    upper = next((s for s in sizes if shares[s] >= share), None)
    lower = max((s for s in sizes if shares[s] < share and (upper is None or s < upper)), default=None)
    return {"under": lower, "at_or_over": upper}


# Round 63 (section 81): the top-30 sweep's lead rule against planted variables, which section 60 left out. The book is
# the sweep's own (``sweep``: side by the sign of the mean weekly rank correlation, L9T held four weeks, the engine's
# costs, five years with the flat 2020 - 2021); its p is against the stored 600 null books (``sweep3/null.json``).
TOP_SENS_BOOKS = 59                        # the top-30 family as last read (round 54, cap54/family-top.json)
# At size 0 the planted variable is fixed per coin, the class of the stored null's fixed half, which sits higher than
# the weekly half (section 44: mean 0.38 against 0.26): 25 of those 300 books have p < 0.05 against the pooled 600.
# 100 seeds at 25/300 fall in 3 .. 14 with probability 0.973 [the binomial]; section 60's 1 .. 10 assumed the null's class.
TOP_SENS_FALSE_ALARM = (3, 14)
TOP_SENS_TOOK = (0.8, 1.1)                 # the median rank correlation at each size above 0, as a share of the size
TOP_SENS_SIDE_FROM, TOP_SENS_SIDE_MIN = 0.05, 95   # from this size up, at least this many seeds are long the high side
TOP_SENS_NULL_FIELDS = ("annual_sharpe", "clears_entry", "decisions_ranked", "long", "mean_rank_correlation",
                        "negative_years", "total_position_annual_pct")


def top_planted(market: xsb.Market, monthly: Mapping[date, Sequence[str]], rho: float, seed: int) -> lab.Variable:
    """:func:`sens_planted` on the top thirty: ``rho`` times the normal score of the coin's next-week return among the
    month's members, plus noise drawn once per coin. It reads the future by construction: never registered."""
    scores: dict[date, dict[str, float]] = {}
    noise: dict[str, float] = {}
    keep = math.sqrt(1.0 - rho * rho)

    def read(m: xsb.Market, symbol: str, day: date) -> float | None:
        if day not in (m.bars.get(symbol) or {}):
            return None
        if day not in scores:
            forward = {s: r for s in monthly.get(date(day.year, day.month, 1), ())
                       if (r := lab.forward_return(m, s, day, lab.HORIZONS[0])) is not None}
            scores[day] = _normal_scores(forward) if rho and forward else {}
        if symbol not in noise:
            noise[symbol] = random.Random(f"plant:{seed}:{symbol}").gauss(0.0, 1.0)
        return rho * scores[day].get(symbol, 0.0) + keep * noise[symbol]
    return read


def top_sens_null_check(market: xsb.Market, null: Mapping[str, Mapping[str, Any]], span: tuple[date, date] = SPAN,
                        *, books: int = SENS_NULL_CHECK, accounting: str = SWEEP_ACCOUNTING) -> list[str]:
    """The first stored null books of each kind built again here; the names whose rows differ (empty: the file holds)."""
    nulls = null_variables()
    names = [f"null_week_{k:03d}" for k in range(books)] + [f"null_fixed_{k:03d}" for k in range(books)]
    again = sweep(market, {n: nulls[n] for n in names}, span, accounting=accounting)
    return [n for n in names if any(again[n].get(f) != null.get(n, {}).get(f) for f in TOP_SENS_NULL_FIELDS)]


def top_sens_run(market: xsb.Market, null: Mapping[str, Mapping[str, Any]], seeds: range, span: tuple[date, date] = SPAN,
                 *, sizes: Sequence[float] = SENS_SIZES, accounting: str = SWEEP_ACCOUNTING) -> dict[str, Any]:
    """Seeds ``seeds`` at every size through the top-30 sweep's own book, each beside the stored null books. Nothing
    is counted unless the first stored null books are built again unchanged."""
    if seeds.start < 0 or seeds.stop > SENS_SEEDS:
        raise ValueError(f"seeds run 0 .. {SENS_SEEDS - 1}")
    differ = top_sens_null_check(market, null, span, accounting=accounting)
    if differ:
        return {"refused": f"stored null books differ when built again: {differ}"}
    monthly = monthly_members(market, span)
    nulls = sorted(b["annual_sharpe"] for b in null.values() if b.get("annual_sharpe") is not None)
    rows = []
    for seed in seeds:
        for size in sizes:
            book = sweep(market, {"plant": ("plant", top_planted(market, monthly, size, seed))}, span,
                         accounting=accounting)["plant"]
            sharpe = book.get("annual_sharpe")
            p = None if sharpe is None else (1 + sum(1 for v in nulls if v >= sharpe)) / (1 + len(nulls))
            rows.append({"seed": seed, "size": size, **{k: book.get(k) for k in ("long", "mean_rank_correlation",
                         "annual_sharpe", "total_position_annual_pct", "clears_entry", "negative_years", "skipped")}, "p": p})
    return {"seeds": [seeds.start, seeds.stop], "null_books": len(nulls), "null_checked": 2 * SENS_NULL_CHECK,
            "accounting": accounting, "rows": rows}


TOP_SENS_TAIL = 0.02                       # each side's binomial tail outside the false-alarm range (round 64)


def top_sens_false_alarm_range(null: Mapping[str, Mapping[str, Any]], *, seeds: int = SENS_SEEDS,
                               tail: float = TOP_SENS_TAIL) -> tuple[int, int]:
    """Round 64 (section 82): the size-0 range from the null file itself. At size 0 the planted variable is of the
    null's fixed-per-coin class, so the rate is the share of the fixed books whose p against the whole null is under
    0.05; the range keeps each binomial tail at or under ``tail``. On round 63's null it is round 63's 3 .. 14."""
    pooled = sorted(b["annual_sharpe"] for b in null.values() if b.get("annual_sharpe") is not None)
    fixed = [b["annual_sharpe"] for n, b in null.items() if n.startswith("null_fixed_") and b.get("annual_sharpe") is not None]
    rate = sum(1 for v in fixed if (1 + sum(1 for w in pooled if w >= v)) / (1 + len(pooled)) < 0.05) / len(fixed)
    mass = [math.comb(seeds, k) * rate ** k * (1 - rate) ** (seeds - k) for k in range(seeds + 1)]
    low = max(k for k in range(seeds + 1) if sum(mass[:k]) <= tail)
    high = min(k for k in range(seeds + 1) if sum(mass[k + 1:]) <= tail)
    return low, high


def top_sens_reading(chunks: Sequence[Mapping[str, Any]], *, books: int = TOP_SENS_BOOKS, q: float = SENS_Q,
                     sizes: Sequence[float] = SENS_SIZES, alarms_range: tuple[int, int] = TOP_SENS_FALSE_ALARM) -> dict[str, Any]:
    """The chunks together (every seed once, every size): per size the seeds that are leads by the top tier's own rule
    (p at or under q / books, Benjamini-Hochberg's first threshold, section 44), the leads that also clear the entry
    rule (section 60's form), those that clear the entry rule, and those under 0.05; the false alarms at size 0; whether
    the plant took (the median rank correlation near each size, the high side from :data:`TOP_SENS_SIDE_FROM`); and
    the bracket around :data:`SENS_SHARE` for both lead counts."""
    rows = [r for c in chunks for r in c["rows"]]
    if len({c.get("accounting", SWEEP_ACCOUNTING) for c in chunks}) != 1:
        raise ValueError("the chunks were held under different accountings")
    seeds = sorted({r["seed"] for r in rows})
    if seeds != list(range(SENS_SEEDS)) or len(rows) != SENS_SEEDS * len(sizes):
        raise ValueError(f"the chunks must hold seeds 0 .. {SENS_SEEDS - 1} once each at every size")
    out: dict[str, Any] = {}
    leads: dict[float, float] = {}
    with_entry: dict[float, float] = {}
    took = True
    for size in sizes:
        at = [r for r in rows if r["size"] == size]
        bh = [r for r in at if r["p"] is not None and r["p"] <= q / books]
        lead = [r for r in bh if r["clears_entry"]]
        leads[size], with_entry[size] = len(bh) / len(at), len(lead) / len(at)
        sharpes = sorted(r["annual_sharpe"] for r in at if r["annual_sharpe"] is not None)
        median_ic = statistics.median(r["mean_rank_correlation"] for r in at if r["mean_rank_correlation"] is not None)
        high = sum(1 for r in at if r["long"] == "high")
        if size > 0:
            took = took and TOP_SENS_TOOK[0] * size <= median_ic <= TOP_SENS_TOOK[1] * size
            took = took and (size < TOP_SENS_SIDE_FROM or high >= TOP_SENS_SIDE_MIN)
        out[f"{size:g}"] = {"lead": len(bh), "lead_with_entry": len(lead), "clears_entry": sum(1 for r in at if r["clears_entry"]),
                            "p_under_0.05": sum(1 for r in at if r["p"] is not None and r["p"] < 0.05),
                            "median_sharpe": sharpes[len(sharpes) // 2] if sharpes else None,
                            "median_rank_correlation": round(median_ic, 4), "long_high": high}
    alarms = out[f"{0.0:g}"]["p_under_0.05"]
    within = alarms_range[0] <= alarms <= alarms_range[1]
    return {"books": books, "first_threshold": q / books, "seeds": SENS_SEEDS, "sizes": out,
            "accounting": chunks[0].get("accounting", SWEEP_ACCOUNTING),
            "false_alarms": alarms, "false_alarms_range": list(alarms_range), "false_alarms_within": within,
            "plant_took": took, "doors_pass": within and took,
            "bracket": sens_bracket(leads), "bracket_with_entry": sens_bracket(with_entry)}


# --- round 65: what the two nulls' gap is made of --------------------------------------------------------------------
# The top-30 sweep's null held four weeks (sweep3, mean 0.32) stands about 0.3 annual Sharpe above the same 600 books
# held weekly (topsens64, mean 0.008). The split below is exact: a book's annual Sharpe is (price + funding - cost) / σ
# x √12 on the complete months, so its three terms add up to it, and a gap between means splits with no order chosen.
NULL_LEGS = ("price", "funding", "cost")
NULL_LEGS_ACCOUNTINGS = ("held4", "held")             # the recorded sweep's, then round 64's
NULL_LEGS_RECORDED = ("long", "mean_rank_correlation", "annual_sharpe", "total_position_annual_pct", "funding_pct")
NULL_LEGS_SUM_TOL = 0.002        # the three terms against the book's annual Sharpe (printed to 3 places)
NULL_LEGS_PCT_TOL = 0.01         # price + funding - cost against net, and net against the recorded yearly return
NULL_LEGS_CARRIER = 0.5          # a leg carries a gap when it is at least half of it ...
NULL_LEGS_AGAINST = 0.25         # ... and the legs pulling the other way are together at most a quarter of it
NULL_LEGS_TAIL = 0.95            # each null's own books at or above its p95 (the sweep reading's p95)


def book_legs(daily: Mapping[date, Mapping[str, float]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """One book's net split into price (``gross``), funding and cost on the same complete months its annual Sharpe
    is read on (``measure``'s own ``funding_pct`` and ``cost_pct`` sum every simulated day; this does not). The three
    Sharpe terms are each leg's monthly mean over the monthly σ of net, x √12, cost counted against: they add up to
    the book's annual Sharpe. The yearly rates are on total position, as the entry rule reads them."""
    months = bs._complete_months(*span)
    sums = {leg: dict.fromkeys(months, 0.0) for leg in (*NULL_LEGS, "net")}
    for day, row in daily.items():
        key = day.strftime("%Y-%m")
        if key in sums["net"]:
            sums["price"][key] += row["gross"]
            sums["funding"][key] += row["funding"]
            sums["cost"][key] += row["cost"]
            sums["net"][key] += row["net"]
    n = len(months)
    sigma = statistics.stdev(sums["net"].values()) if n >= 2 else 0.0
    mean = {leg: statistics.fmean(v.values()) if n else 0.0 for leg, v in sums.items()}
    sign = {"price": 1, "funding": 1, "cost": -1}
    return {"months": n, "monthly_net_sigma": round(sigma, 8),
            "sharpe_terms": None if sigma == 0 else {leg: round(sign[leg] * mean[leg] / sigma * math.sqrt(12), 6)
                                                     for leg in NULL_LEGS},
            "annual_pct": {leg: round(sum(sums[leg].values()) * 100 / bs.POSITION_TOTAL / (n / 12), 4) if n else None
                           for leg in (*NULL_LEGS, "net")}}


def _legs_carrier(parts: Mapping[str, float]) -> str:
    """The leg that carries a gap made of ``parts`` (each leg's contribution, cost already counted against), or
    ``mixed`` when none is half of it or the legs pulling the other way are more than a quarter of it."""
    gap = sum(parts.values())
    if gap == 0:
        return "mixed"
    shares = {k: v / gap for k, v in parts.items()}
    against = -sum(s for s in shares.values() if s < 0)
    best = max(shares, key=lambda k: shares[k])
    return best if shares[best] >= NULL_LEGS_CARRIER and against <= NULL_LEGS_AGAINST else "mixed"


def _legs_summary(books: Mapping[str, Mapping[str, Any]], names: Iterable[str]) -> dict[str, Any]:
    rows = [books[n] for n in names]

    def mean(read: Callable[[Mapping[str, Any]], float]) -> float:
        return round(statistics.fmean(read(r) for r in rows), 4)

    return {"books": len(rows), "mean_annual_sharpe": mean(lambda r: r["annual_sharpe"]),
            "mean_sharpe_terms": {leg: mean(lambda r, leg=leg: r["legs"]["sharpe_terms"][leg]) for leg in NULL_LEGS},
            "mean_annual_pct": {leg: mean(lambda r, leg=leg: r["legs"]["annual_pct"][leg]) for leg in (*NULL_LEGS, "net")},
            "mean_monthly_net_sigma_pct": mean(lambda r: r["legs"]["monthly_net_sigma"] * 100)}


def _legs_gap(four: Mapping[str, Any], weekly: Mapping[str, Any]) -> dict[str, Any]:
    """Four-week minus weekly: the Sharpe gap by term, the yearly-return gap by leg (cost against), and the reading."""
    sharpe = {leg: round(four["mean_sharpe_terms"][leg] - weekly["mean_sharpe_terms"][leg], 4) for leg in NULL_LEGS}
    pct = {leg: round(four["mean_annual_pct"][leg] - weekly["mean_annual_pct"][leg], 4) for leg in ("price", "funding")}
    pct["cost"] = round(weekly["mean_annual_pct"]["cost"] - four["mean_annual_pct"]["cost"], 4)
    by_sharpe, by_pct = _legs_carrier(sharpe), _legs_carrier(pct)
    if sum(sharpe.values()) * sum(pct.values()) <= 0:
        carrier = "sigma"            # the yearly return and the Sharpe move apart: the gap is in σ, no leg's
    elif "mixed" in (by_sharpe, by_pct):
        carrier = "mixed"
    else:
        carrier = by_sharpe if by_sharpe == by_pct else "sigma"
    return {"sharpe_gap": round(four["mean_annual_sharpe"] - weekly["mean_annual_sharpe"], 4), "sharpe_by_term": sharpe,
            "annual_pct_gap": round(four["mean_annual_pct"]["net"] - weekly["mean_annual_pct"]["net"], 4),
            "annual_pct_by_leg": pct, "carrier_by_sharpe": by_sharpe, "carrier_by_pct": by_pct, "carrier": carrier}


def null_legs_reading(four: Mapping[str, Any], weekly: Mapping[str, Any], recorded_four: Mapping[str, Any],
                      recorded_weekly: Mapping[str, Any]) -> dict[str, Any]:
    """Round 65 (section 83). The doors first: the two new null files are the recorded ones built again, field for
    field, book for book, and every book's legs add up. Only when every door passes does the reading carry a leg:
    per half (redrawn weekly, fixed per coin) the means under each accounting and the gap's carrier, the pooled
    figure beside them (not judged), and each null's own tail (its books at or above its p95, not paired)."""
    files = {"four": four, "weekly": weekly, "recorded_four": recorded_four, "recorded_weekly": recorded_weekly}
    want = {"four": "held4", "weekly": "held", "recorded_four": "held4", "recorded_weekly": "held"}
    doors: dict[str, Any] = {}
    doors["1_accounting_and_logic"] = all(f.get("accounting") == want[k] and f.get("logic") == SWEEP_LOGIC
                                          for k, f in files.items())
    names = sorted(four.get("books", {}))
    doors["2_same_600_names"] = len(names) == SWEEP_NULLS and all(sorted(f.get("books", {})) == names for f in files.values())
    if not (doors["1_accounting_and_logic"] and doors["2_same_600_names"]):
        return {"doors": doors, "doors_pass": False}
    differ = {pair: sorted(n for n in names for k in NULL_LEGS_RECORDED
                           if files[pair]["books"][n].get(k) != files[f"recorded_{pair}"]["books"][n].get(k))
              for pair in ("four", "weekly")}
    doors["3_recorded_books_again"] = {pair: len(set(v)) for pair, v in differ.items()}
    doors["4_same_side"] = sum(1 for n in names if four["books"][n]["long"] != weekly["books"][n]["long"])
    bad, months = [], set()
    for pair in ("four", "weekly"):
        for n in names:
            book = files[pair]["books"][n]
            legs = book.get("legs") or {}
            terms, pct = legs.get("sharpe_terms"), legs.get("annual_pct") or {}
            months.add(legs.get("months"))
            if (terms is None or book.get("annual_sharpe") is None or None in pct.values() or len(pct) != 4
                    or abs(sum(terms.values()) - book["annual_sharpe"]) > NULL_LEGS_SUM_TOL
                    or abs(pct["price"] + pct["funding"] - pct["cost"] - pct["net"]) > NULL_LEGS_PCT_TOL
                    or abs(pct["net"] - book["total_position_annual_pct"]) > NULL_LEGS_PCT_TOL):
                bad.append(f"{pair}:{n}")
    doors["5_legs_add_up"] = {"books_failing": len(bad), "months": sorted(m for m in months if m is not None)}
    passed = (not any(doors["3_recorded_books_again"].values()) and doors["4_same_side"] == 0 and not bad
              and len(months) == 1 and None not in months)
    if not passed:
        return {"doors": doors, "doors_pass": False}
    halves = {"week": [n for n in names if n.startswith("null_week_")], "fixed": [n for n in names if n.startswith("null_fixed_")]}
    halves["all"] = names
    out: dict[str, Any] = {}
    for half, members in halves.items():
        a, b = _legs_summary(four["books"], members), _legs_summary(weekly["books"], members)
        out[half] = {"four": a, "weekly": b, "gap": _legs_gap(a, b)}
    tails = {}
    for pair in ("four", "weekly"):
        sharpes = sorted(files[pair]["books"][n]["annual_sharpe"] for n in names)
        line = sharpes[int(NULL_LEGS_TAIL * (len(sharpes) - 1))]
        members = [n for n in names if files[pair]["books"][n]["annual_sharpe"] >= line]
        tails[pair] = {"p95": line, "names_in_week_half": sum(1 for n in members if n.startswith("null_week_")),
                       **_legs_summary(files[pair]["books"], members), "members": members}
    tail_gap = _legs_gap(tails["four"], tails["weekly"])
    return {"doors": doors, "doors_pass": True, "halves": out, "judged_on": ["week", "fixed"],
            "tails": {"four": {k: v for k, v in tails["four"].items() if k != "members"},
                      "weekly": {k: v for k, v in tails["weekly"].items() if k != "members"},
                      "in_both": len(set(tails["four"]["members"]) & set(tails["weekly"]["members"])),
                      "gap_not_paired": tail_gap}}


# --- round 66: the top-30 sweep's books held weekly (Thomas 2026-11-19, "지금 열어줘") -----------------------------------
# Section 44.4 kept a book that failed the top-30 sweep from being measured again under another logic; Thomas opened
# this one sweep: the recorded family's books, the same logic (L9T) and costs, held weekly (``held``), read against
# round 64's weekly null. Each group first builds its books four-weekly again and must give the recorded rows back.
WEEKLY_TOP_ACCOUNTING = "held"
WEEKLY_TOP_RECORD_KEYS = ("long", "annual_sharpe", "total_position_annual_pct", "clears_entry", "negative_years")
WEEKLY_TOP_LOADERS = {"depth": "hold_depth"}          # a group the sweep has no loader for, loaded alone here
WEEKLY_TOP_MAY_LEAVE = frozenset({"depth"})           # the only group the reading may miss (its load or its door)
WEEKLY_TOP_TIER = "top30"                             # a struck variable (``signal_lab.no_book``) gets no weekly book


def weekly_top_names(record: Mapping[str, Any], groups: set[str]) -> dict[str, tuple[str, lab.Variable]]:
    """The recorded top-30 family's books of ``groups`` that are not struck (section 84: nine of the 59 are, and get
    no book on any tier), by name, from the registry. Raises ``ValueError`` when the
    record names a book the registry does not hold or names none of these groups."""
    registry = lab.variables()
    rows = [r for r in record["all"] if r["group"] in groups and not lab.no_book(r["variable"], WEEKLY_TOP_TIER)]
    unknown = sorted(r["variable"] for r in rows if r["variable"] not in registry)
    if unknown or not rows:
        raise ValueError(f"the recorded family has no books of {sorted(groups)}" if not rows else f"not registered: {unknown}")
    return {r["variable"]: registry[r["variable"]] for r in rows}


def weekly_top_sweep(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]], record: Mapping[str, Any],
                     span: tuple[date, date] = SPAN, *, simulate4: Callable[..., Any] | None = None,
                     simulate1: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Round 66 for one load. The books are built four-weekly first and must give the recorded family's rows back on
    :data:`WEEKLY_TOP_RECORD_KEYS`; when one does not, nothing weekly is built and only the names are returned. Then
    the same books are held weekly, with their legs."""
    recorded = {r["variable"]: r for r in record["all"]}
    again = sweep(market, names, span, simulate=simulate4, accounting=SWEEP_ACCOUNTING)
    differ = sorted(n for n in names if again[n].get("skipped") or n not in recorded
                    or any(again[n].get(k) != recorded[n].get(k) for k in WEEKLY_TOP_RECORD_KEYS))
    if differ:
        return {"refused": "recorded books do not build again four-weekly", "differ": differ}
    return {"door": {"recorded_books_again": len(names)},
            "books": sweep(market, names, span, simulate=simulate1, accounting=WEEKLY_TOP_ACCOUNTING, legs=True)}


def weekly_top_family(runs: Sequence[Mapping[str, Any]], null: Mapping[str, Any], record: Mapping[str, Any],
                      *, q: float = 0.10) -> dict[str, Any]:
    """The round-66 family: every book of the runs against the weekly null, read as the top-30 sweep is read
    (:func:`sweep_reading`). Blocks when a run refused or is held another way, when a book is outside the recorded
    family, skipped or built twice, when the null is not the weekly book's, or when a recorded book is missing from a
    group other than :data:`WEEKLY_TOP_MAY_LEAVE`. The family is the books present: the recorded 59 less the struck
    nine (a struck book present blocks, as one outside the family)."""
    family_names = {r["variable"]: r["group"] for r in record["all"] if not lab.no_book(r["variable"], WEEKLY_TOP_TIER)}
    books: dict[str, Mapping[str, Any]] = {}
    problems = []
    if null.get("accounting") != WEEKLY_TOP_ACCOUNTING or null.get("logic") != SWEEP_LOGIC or len(null.get("books", {})) != SWEEP_NULLS:
        problems.append("the null is not the weekly book's 600 null books")
    for run in runs:
        if run.get("refused") or run.get("accounting") != WEEKLY_TOP_ACCOUNTING or run.get("command") != "weekly-top":
            problems.append(f"run {run.get('only')}: refused or not a weekly-top run")
            continue
        for name, body in run["books"].items():
            if name in books or name not in family_names or body.get("skipped") or body.get("annual_sharpe") is None:
                problems.append(f"book {name}: twice, outside the family, or unread")
            books[name] = body
    left = sorted(n for n in family_names if n not in books)
    if any(family_names[n] not in WEEKLY_TOP_MAY_LEAVE for n in left):
        problems.append(f"missing books outside {sorted(WEEKLY_TOP_MAY_LEAVE)}: {[n for n in left if family_names[n] not in WEEKLY_TOP_MAY_LEAVE]}")
    if len(books) > FAMILY_MAX:
        problems.append(f"{len(books)} books pass the family's cap of {FAMILY_MAX}")
    if problems:
        return {"blocked": True, "problems": problems}
    reading = sweep_reading(books, null["books"], q=q)
    survivors = sorted(r["variable"] for r in reading["survive_benjamini_hochberg"])
    fixed = [v["annual_sharpe"] for k, v in null["books"].items() if k.startswith("null_fixed_") and v.get("annual_sharpe") is not None]
    # Section 84: a fact line per survivor, not a rule. The p runs light for slow variables (section 82.5: 23 of the
    # 300 fixed-noise books sit under 0.05 against the pooled null), so the fixed half's count is printed beside it.
    return {"blocked": False, "family": len(books), "left_out": left, "first_threshold": q / len(books),
            "reading": reading,
            "survivors": {n: {"legs_annual_pct": books[n]["legs"]["annual_pct"],
                              "fixed_nulls_at_or_above": sum(1 for v in fixed if v >= books[n]["annual_sharpe"]),
                              "fixed_nulls": len(fixed)} for n in survivors}}


def sens_run(market: xsb.Market, family: str, null: Mapping[str, Mapping[str, Any]], span: tuple[date, date] = SPAN,
             *, sizes: Sequence[float] = SENS_SIZES, seeds: int = SENS_SEEDS) -> dict[str, Any]:
    """Every size and seed through the sweep's book, each beside the stored null books: the shares of seeds that
    are leads, that clear the entry rule, and whose p is under the threshold, with the sizes in four words."""
    spec = SENS_FAMILIES[family]
    tier = sens_tier(market, family, span)
    differ = sens_null_check(tier, null)
    if differ:
        return {"refused": f"stored null books differ when recomputed: {differ}", "family": family}
    start = spec["start"]
    nulls = _null_sharpes(null, start.isoformat(), len(tier.months(start)))
    beside = [t for t in (tier.turnover(tier.fixed(f"turnover:{k}")) for k in range(TIER_SWEEP_TURNOVER_NULLS)) if t is not None]
    rows: dict[str, Any] = {}
    late = []
    for rho in sizes:
        books = []
        for seed in range(seeds):
            read = sens_planted(tier, rho, seed)
            book = sens_book(tier, read, start, later=spec["later_years"])
            if book["own_start"] is None or date.fromisoformat(book["own_start"]) > start:
                late.append((rho, seed))
            above = sum(1 for v in nulls if book["annual_sharpe"] is not None and v >= book["annual_sharpe"])
            book["p"] = (1 + above) / (1 + len(nulls))
            book["lead"] = sens_lead(book, book["p"], spec)
            if seed < SENS_TURNOVER_SEEDS:
                book["turnover"] = tier.turnover(read)
            books.append(book)
        med = lambda key: statistics.median(b[key] for b in books if b.get(key) is not None)     # noqa: E731
        rows[str(rho)] = {
            "lead_share": sum(b["lead"] for b in books) / seeds,
            "entry_share": sum(bool(b["clears_entry"]) for b in books) / seeds,
            "p_share": sum(b["p"] <= SENS_Q / spec["books"] for b in books) / seeds,
            "p_under_0.05": sum(b["p"] < 0.05 for b in books),
            "later_years_share": (sum(bool(b.get("later_years", {}).get("passes")) for b in books) / seeds
                                  if spec["later_years"] else None),
            "median": {k: med(k) for k in ("mean_rank_correlation", "annual_sharpe", "total_position_annual_pct",
                                           "before_cost_annual_pct", "cost_annual_pct", "months")},
            "turnover": [b["turnover"] for b in books if "turnover" in b]}
    zero = rows[str(sizes[0])]["p_under_0.05"] if sizes and sizes[0] == 0 else None
    false_alarm = zero is not None and not SENS_FALSE_ALARM[0] <= zero <= SENS_FALSE_ALARM[1]
    shares = {key: {float(r): body[key] for r, body in rows.items()} for key in ("lead_share", "entry_share", "p_share")}
    return {"family": family, "record": spec["record"], "tier": spec["tier"], "books_in_family": spec["books"],
            "threshold": SENS_Q / spec["books"], "start": start.isoformat(), "months": len(tier.months(start)),
            "null_books": len(nulls), "null_max": nulls[-1] if nulls else None,
            "null_turnover_mean": round(statistics.fmean(beside), 4) if beside else None,
            "null_check": "matches", "own_start_later": late,
            "false_alarm": {"p_under_0.05_at_zero": zero, "range": list(SENS_FALSE_ALARM), "stop": false_alarm},
            "sizes": rows,
            "brackets": None if false_alarm or late else {key: sens_bracket(v) for key, v in shares.items()}}


# --- round 75 (section 93): L25's door — planted effects that turn over, L22 and L25 side by side ------------------
# Section 92.6: a plant whose noise is drawn once per coin barely trades (rounds 60, 63, 64), so a logic that cuts
# turnover shows nothing on it. Here the noise is AR(1) week to week, and the effect is planted two ways: from the
# coming week (it does not persist) and from the coming four weeks (it does). L22 is read against the recorded
# ranks 31-100 null; L25 against the same null variables built as L25 books.
L25_BLEND = 0.5
COST_DOOR_BOOKS = 41                       # the recorded ranks 31-100 family, less its four struck books
COST_DOOR_SIZES = (0.0, 0.03, 0.05, 0.08, 0.10, 0.13)
COST_DOOR_PLANTS = ("week", "month")
COST_DOOR_PHI = 0.8                        # weekly rank persistence about 0.79 with no effect (6/pi asin(phi/2))
COST_DOOR_MONTH_WEEKS = 4
COST_DOOR_ALARM_MAX = 10                   # at size 0, seeds with p < 0.05 (the planted books trade more than the nulls)
COST_DOOR_LOGICS = {"L22": None, "L25": L25_BLEND}


def cost_door_noise(tier: TierSweep, seed: int) -> Callable[[str, date], float | None]:
    """AR(1) noise per coin over the tier's decision days, a function of (seed, coin, day) alone: each coin's series
    is drawn whole from its own generator the first time it is asked for, so the order of the calls never matters."""
    days, keep = tier.days, math.sqrt(1.0 - COST_DOOR_PHI ** 2)
    index = {d: i for i, d in enumerate(days)}
    series: dict[str, list[float]] = {}

    def value(symbol: str, day: date) -> float | None:
        if symbol not in series:
            rng = random.Random(f"cost-door:{seed}:{symbol}")
            x, out = rng.gauss(0.0, 1.0), []
            for _ in days:
                out.append(x)
                x = COST_DOOR_PHI * x + keep * rng.gauss(0.0, 1.0)
            series[symbol] = out
        i = index.get(day)
        return None if i is None else series[symbol][i]
    return value


def cost_door_planted(tier: TierSweep, rho: float, seed: int, plant: str) -> lab.Variable:
    """A planted variable whose rank correlation with the coming week is about ``rho``. ``week``: ``rho`` times the
    normal score of the coming week's return. ``month``: ``2 rho`` times the normal score of the coming four weeks'
    summed returns (the weeks inside the span), which carries about ``rho`` into each of them and persists. The rest
    is :func:`cost_door_noise`. It reads the future by construction and is never registered."""
    noise = cost_door_noise(tier, seed)
    coef = rho if plant == "week" else min(2 * rho, 0.99)
    keep = math.sqrt(1.0 - coef * coef)
    scores: dict[date, dict[str, float]] = {}

    def signal(day: date) -> dict[str, float]:
        if day not in scores:
            first = tier.forward(day)
            if plant == "week" or not first:
                scores[day] = _normal_scores(first) if rho and first else {}
            else:
                total = dict(first)
                for k in range(1, COST_DOOR_MONTH_WEEKS):
                    for s, v in tier.forward(day + timedelta(days=7 * k)).items():
                        if s in total:
                            total[s] += v
                scores[day] = _normal_scores(total) if rho else {}
        return scores[day]

    def read(market: xsb.Market, symbol: str, day: date) -> float | None:
        if day not in (market.bars.get(symbol) or {}):
            return None
        n = noise(symbol, day)
        if n is None:
            return None
        return coef * signal(day).get(symbol, 0.0) + keep * n
    return read


def cost_door_book(tier: TierSweep, read: lab.Variable, start: date, blend: float | None) -> dict[str, Any]:
    """One planted variable as one logic's book on the family's months: the side its own rank correlation names
    (the same for both logics), the monthly nets, the entry rule."""
    months = tier.months(start)
    ics = tier.ics(read)
    way, mean = tier_side(ics, start)
    rows = tier.monthly_rows(read, way, blend=blend)
    report = tier_reading(rows, months)
    cost = sum(rows.get(m, {}).get("cost", 0.0) for m in months) * 100
    return {"long": "high" if way > 0 else "low", "mean_rank_correlation": None if mean is None else round(mean, 4),
            "annual_sharpe": report["annual_sharpe"], "total_position_annual_pct": report["total_position_annual_pct"],
            "clears_entry": report["clears_entry"],
            "cost_annual_pct": bs.total_position_annual_pct(round(cost, 2), report["months"])}


def cost_door_null(tier: TierSweep, keys: Sequence[int], start: date) -> dict[str, Any]:
    """The recorded null variables (``tier:k``) as L25 books: each on the side its own rank correlation names from
    ``start`` only (the side :func:`_null_sharpes` reads), stored in that file's shape."""
    out = {}
    for k in keys:
        read = tier.fixed(f"tier:{k}")
        ics = tier.ics(read)
        way, _mean = tier_side(ics, start)
        side = "high" if way > 0 else "low"
        out[f"tier:{k}"] = {"ics": {d.isoformat(): round(ic, 6) for d, ic in ics.items()},
                            side: {m: round(r["net"], 8) for m, r in tier.monthly_rows(read, way, blend=L25_BLEND).items()},
                            "blend": L25_BLEND}
    return out


def cost_door_chunk(tier: TierSweep, nulls: Mapping[str, Sequence[float]], seeds: Sequence[int], start: date,
                    *, sizes: Sequence[float] = COST_DOOR_SIZES) -> list[dict[str, Any]]:
    """Every plant, size and seed of the chunk through both logics, each beside its own null's Sharpes."""
    rows = []
    for plant in COST_DOOR_PLANTS:
        for rho in sizes:
            for seed in seeds:
                read = cost_door_planted(tier, rho, seed, plant)
                for logic, blend in COST_DOOR_LOGICS.items():
                    book = cost_door_book(tier, read, start, blend)
                    sharpe = book["annual_sharpe"]
                    above = sum(1 for v in nulls[logic] if sharpe is not None and v >= sharpe)
                    p = (1 + above) / (1 + len(nulls[logic]))
                    rows.append({"plant": plant, "size": rho, "seed": seed, "logic": logic, **book, "p": p,
                                 "lead": sharpe is not None and p <= SENS_Q / COST_DOOR_BOOKS})
    return rows


def cost_door_reading(rows: Sequence[Mapping[str, Any]], seeds: int, *, sizes: Sequence[float] = COST_DOOR_SIZES) -> dict[str, Any]:
    """Section 93.4: per plant and logic, the lead and entry shares by size and the 80% bracket; the doors (every
    seed once per plant, size and logic; the two logics' rank correlations and sides equal row for row; the plant
    took; at most :data:`COST_DOOR_ALARM_MAX` false alarms at size 0); and the rule on the month plant."""
    doors: dict[str, Any] = {}
    keyed = {(r["plant"], r["size"], r["seed"], r["logic"]): r for r in rows}
    want = {(pl, s, sd, lg) for pl in COST_DOOR_PLANTS for s in sizes for sd in range(seeds) for lg in COST_DOOR_LOGICS}
    doors["1_complete"] = set(keyed) == want and len(rows) == len(want)
    if not doors["1_complete"]:
        return {"doors": doors, "doors_pass": False}
    doors["2_paired"] = sum(1 for (pl, s, sd, lg) in want if lg == "L25"
                            and (keyed[(pl, s, sd, lg)]["mean_rank_correlation"], keyed[(pl, s, sd, lg)]["long"])
                            != (keyed[(pl, s, sd, "L22")]["mean_rank_correlation"], keyed[(pl, s, sd, "L22")]["long"]))
    out: dict[str, Any] = {}
    took, alarms = {}, {}
    for plant in COST_DOOR_PLANTS:
        out[plant] = {}
        for logic in COST_DOOR_LOGICS:
            shares = {}
            for rho in sizes:
                at = [keyed[(plant, rho, sd, logic)] for sd in range(seeds)]
                ics = sorted(r["mean_rank_correlation"] for r in at if r["mean_rank_correlation"] is not None)
                median_ic = ics[len(ics) // 2] if ics else 0.0
                high = sum(1 for r in at if r["long"] == "high")
                if rho > 0:
                    ok = TOP_SENS_TOOK[0] * rho <= median_ic <= TOP_SENS_TOOK[1] * rho
                    ok = ok and (rho < TOP_SENS_SIDE_FROM or high >= TOP_SENS_SIDE_MIN * seeds / SENS_SEEDS)
                    took[(plant, rho)] = took.get((plant, rho), True) and ok
                else:
                    alarms[(plant, logic)] = sum(1 for r in at if r["p"] < 0.05)
                shares[f"{rho:g}"] = {"lead": sum(r["lead"] for r in at) / seeds,
                                      "entry": sum(bool(r["clears_entry"]) for r in at) / seeds,
                                      "median_rank_correlation": round(median_ic, 4), "long_high": high,
                                      "median_cost_annual_pct": statistics.median(
                                          [r["cost_annual_pct"] for r in at if r["cost_annual_pct"] is not None] or [0.0])}
            out[plant][logic] = {"sizes": shares, "bracket": sens_bracket({float(k): v["lead"] for k, v in shares.items()})}
    doors["3_plant_took"] = all(took.values())
    doors["4_false_alarms"] = {f"{p}:{l}": n for (p, l), n in alarms.items()}
    passed = doors["2_paired"] == 0 and doors["3_plant_took"] and all(n <= COST_DOOR_ALARM_MAX for n in alarms.values())
    if not passed:
        return {"doors": doors, "doors_pass": False}
    month = out["month"]
    gains = [out["month"]["L25"]["sizes"][f"{r:g}"]["lead"] - out["month"]["L22"]["sizes"][f"{r:g}"]["lead"] for r in sizes]
    neighbours = any(gains[i] >= 0.20 and gains[i + 1] >= 0.20 for i in range(len(gains) - 1))
    lower = _bracket_upper(month["L25"]["bracket"]), _bracket_upper(month["L22"]["bracket"])
    step_down = lower[0] is not None and (lower[1] is None or sizes.index(lower[0]) < sizes.index(lower[1]))
    return {"doors": doors, "doors_pass": True, "plants": out,
            "rule": {"month_gain_by_size": dict(zip((f"{r:g}" for r in sizes), (round(g, 2) for g in gains))),
                     "two_neighbours_20pp": neighbours, "bracket_upper": {"L25": lower[0], "L22": lower[1]},
                     "bracket_one_step_lower": step_down, "ask_thomas": neighbours or step_down}}


def _bracket_upper(bracket: Mapping[str, Any] | None) -> float | None:
    """The smallest size at which the share reaches :data:`SENS_SHARE`, from :func:`sens_bracket`'s reading."""
    if not bracket:
        return None
    upper = bracket.get("at_or_over")
    return None if upper is None else float(upper)


# --- round 76 (section 94): L6's ceiling on the recorded null books ----------------------------------------------------

L6_FLOOR_PCT = 15.0                # a year on total position at zero cost: the floor, as section 92.1 reads a ceiling
L6_UNUSABLE_PCT = 30.0             # a tier whose null 95th percentile reaches this cannot tell a book from the drift
L6_BETA_MISSING_MAX = 0.05         # of the long side's weight over a tier's null books, hedged at beta 1: more stops
L6_TOLERANCE = 1e-9
L6_LEGS = ("long", "short", "alts", "hedge")


def l6_book(tier: TierSweep, read: lab.Variable, way: int, betas: dict[tuple[str, date], float | None]) -> dict[str, Any]:
    """Section 94: one book at zero cost, twice. L22 split by side (``long`` / ``short``), and L6: L22's long side
    as it is, with Bitcoin sold against the sum of each long's weight times its 60-day beta (H-F1's leg, ``bs._beta``;
    a coin with no beta is hedged at 1 and its weight counted). Each leg's price and funding summed by calendar month,
    and the long weight without a beta beside the long weight in all."""
    market = tier.market
    inner = tier.weigher(read, way)
    targets: dict[date, dict[str, float]] = {}
    missing = {"without_beta": 0.0, "long_weight": 0.0}

    def l22(market_: xsb.Market, members: Sequence[str], day: date, signal: str, *, seed: str | None = None) -> dict[str, float]:
        targets[day] = inner(market_, members, day, signal, seed=seed)
        return targets[day]

    def l6(market_: xsb.Market, members: Sequence[str], day: date, signal: str, *, seed: str | None = None) -> dict[str, float]:
        weights = inner(market_, members, day, signal, seed=seed)
        if HEDGE in weights:
            raise ValueError(f"{HEDGE} is a member of the tier on {day}: it cannot be the hedge too")
        longs = {s: w for s, w in weights.items() if w > 0}
        hedge = 0.0
        for s, w in longs.items():
            if (s, day) not in betas:
                betas[(s, day)] = bs._beta(market_, s, day, DEEP_BETA_DAYS)
            beta = betas[(s, day)]
            if beta is None:
                missing["without_beta"] += w
                beta = 1.0
            missing["long_weight"] += w
            hedge -= w * beta
        return {**longs, HEDGE: hedge} if longs and hedge else longs

    zero = lambda _symbol: 0.0                                              # noqa: E731
    start, end = tier.span
    sims = (simulate_held(market, bs.CADENCE, {}, start=start, end=end, weigher=l22, unit_of=zero,
                          leg_of=lambda s, day: "long" if targets.get(day, {}).get(s, 0.0) > 0 else "short"),
            simulate_held(market, bs.CADENCE, {}, start=start, end=end, weigher=l6, unit_of=zero,
                          leg_of=lambda s, day: "hedge" if s == HEDGE else "alts"))
    monthly: dict[str, dict[str, float]] = {}
    for sim in sims:
        for day, row in sim["daily"].items():
            month = monthly.setdefault(_month(day), dict.fromkeys(L6_LEGS, 0.0))
            for leg, value in row.get("legs", {}).items():
                month[leg] += value
    return {"monthly": monthly, **missing}


def l6_hedge_door(market: xsb.Market, span: tuple[date, date] = SPAN) -> str | None:
    """Why the hedge leg cannot be counted on this market, or None: a bar on every day of the span and funding on file."""
    bars = market.bars.get(HEDGE) or {}
    day, gaps = span[0], 0
    while day <= span[1]:
        gaps += day not in bars
        day += timedelta(days=1)
    if gaps:
        return f"{HEDGE} has no bar on {gaps} day(s) of the span"
    if not xsb.funding_on(market, HEDGE, span[0])[1]:
        return f"{HEDGE} has no funding on file"
    return None


def l6_chunk(tier: TierSweep, keys: Sequence[int], start: date, *, door_books: int = SENS_NULL_CHECK) -> list[dict[str, Any]]:
    """The recorded null variables (``tier:k``) on the side their own rank correlation names from ``start``, through
    :func:`l6_book`, each leg as a yearly rate on total position over the family's months. The first ``door_books``
    are also built at the stressed cost: both sides at zero cost must give that book's net plus cost, month by month.
    For every book the L6 alts must be the L22 long side, month by month."""
    months = tier.months(start)
    years = len(months) / 12
    betas: dict[tuple[str, date], float | None] = {}
    rows = []
    for k in keys:
        read = tier.fixed(f"tier:{k}")
        way, _mean = tier_side(tier.ics(read), start)
        built = l6_book(tier, read, way, betas)
        monthly = built["monthly"]
        zero = dict.fromkeys(L6_LEGS, 0.0)
        alts_is_long = all(abs(monthly[m]["alts"] - monthly[m]["long"]) <= L6_TOLERANCE for m in monthly)
        sides_add_up = None
        if k < door_books:
            stressed = tier.monthly_rows(read, way)
            sides_add_up = all(abs(monthly.get(m, zero)["long"] + monthly.get(m, zero)["short"]
                                   - stressed.get(m, {}).get("net", 0.0) - stressed.get(m, {}).get("cost", 0.0)) <= L6_TOLERANCE
                               for m in set(monthly) | set(stressed))
        pct = {leg: round(sum(monthly.get(m, zero)[leg] for m in months) * 100 / bs.POSITION_TOTAL / years, 4)
               for leg in L6_LEGS}
        rows.append({"key": k, "long": "high" if way > 0 else "low", "annual_pct": pct,
                     "l22_ceiling_pct": round(pct["long"] + pct["short"], 4),
                     "l6_ceiling_pct": round(pct["alts"] + pct["hedge"], 4),
                     "without_beta": round(built["without_beta"], 8), "long_weight": round(built["long_weight"], 8),
                     "alts_is_long": alts_is_long, "sides_add_up": sides_add_up})
    return rows


def _percentile(values: Sequence[float], share: float) -> float | None:
    """The value at rank ceil(share x n) of the sorted values (the 570th of 600 for 0.95)."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(share * len(ordered)), 1) - 1]


def l6_reading(rows: Sequence[Mapping[str, Any]], books: int = SWEEP_NULLS) -> dict[str, Any]:
    """Section 94.3: the doors (every null book once; both sides add up on the door books; the alts are the long side
    everywhere; the long weight without a beta under :data:`L6_BETA_MISSING_MAX`), the distributions, and the bar a
    real book's L6 ceiling would have to clear."""
    doors: dict[str, Any] = {"1_complete": sorted(r["key"] for r in rows) == list(range(books))}
    if not doors["1_complete"]:
        return {"doors": doors, "doors_pass": False}
    checked = [r["sides_add_up"] for r in rows if r["sides_add_up"] is not None]
    doors["2_sides_add_up"] = {"books": len(checked), "pass": bool(checked) and all(checked)}
    doors["3_alts_is_long"] = all(r["alts_is_long"] for r in rows)
    weight = sum(r["long_weight"] for r in rows)
    doors["4_without_beta_share"] = round(sum(r["without_beta"] for r in rows) / weight, 6) if weight else None
    passed = (doors["2_sides_add_up"]["pass"] and doors["3_alts_is_long"]
              and doors["4_without_beta_share"] is not None and doors["4_without_beta_share"] <= L6_BETA_MISSING_MAX)
    if not passed:
        return {"doors": doors, "doors_pass": False}

    def spread(values: list[float]) -> dict[str, Any]:
        return {"median": round(statistics.median(values), 2), "p95": round(_percentile(values, 0.95), 2),
                "max": round(max(values), 2), "min": round(min(values), 2),
                "at_or_over_floor": sum(1 for v in values if v >= L6_FLOOR_PCT)}

    l6 = [r["l6_ceiling_pct"] for r in rows]
    p95 = _percentile(l6, 0.95)
    return {"doors": doors, "doors_pass": True, "books": len(rows),
            "l6_ceiling": spread(l6), "l22_ceiling": spread([r["l22_ceiling_pct"] for r in rows]),
            "legs_median": {leg: round(statistics.median(r["annual_pct"][leg] for r in rows), 2) for leg in L6_LEGS},
            "rule": {"bar_pct": round(max(L6_FLOOR_PCT, p95), 2), "usable": p95 < L6_UNUSABLE_PCT}}


# --- round 45 (section 63): positioning on ranks 101+, from a fetch of its own -------------------------------------------

HOST_COMMANDS = ("lower-positioning-digest", "lower-positioning-build", "lower-positioning-seal",
                 "lower-spot-digest", "lower-spot-fetch", "lower-spot-seal", "top-account-build")
LOWER_METRICS_ROOT = "archive-metrics-lower"     # beside the shared root, which M04's screen reads and fetches into
LOWER_METRICS_DAILY = "metrics-daily-lower"      # beside derived/metrics-daily, which M04's screen reads
LOWER_METRICS_PLAN = "plan.json"
LOWER_METRICS_COMPLETE = "complete.json"         # written only when every planned day is on disk or answered absent
LOWER_METRICS_WINDOW = 210                       # days before a decision a positioning variable reads (six 30-day steps)
METRICS_FIRST_DAY = date(2020, 9, 27)            # the archive's first metrics day on disk (the shared root's file names)


def lower_metrics_plan(market: xsb.Market, shared: Path, span: tuple[date, date] = SPAN, *,
                       members: Callable[[date], Sequence[str]] | None = None) -> dict[str, Any]:
    """The metrics days the positioning variables read on ranks 101+: for every weekly decision of the span, every
    coin the tier holds, the :data:`LOWER_METRICS_WINDOW` days before it, from the archive's first metrics day and
    the coin's first bar on. Days already in the shared root, or answered absent there, are not asked again. Spans
    are cut at calendar months so a fetch can stop between them. Reads file names and bars only.

    ``members`` gives another tier's members per decision day (round 121: ranks 31-100 on the confirm span)."""
    if members is None:
        members = lambda day, _tier=LowerTier(market, span): _tier.at(day)[0]   # noqa: E731
    decisions = [d for d in sundays(span) if span[0] <= d <= span[1]]
    need: dict[str, set[date]] = {}
    for day in decisions:
        for symbol in members(day):
            first = max(METRICS_FIRST_DAY, min(market.bars[symbol]))
            for k in range(LOWER_METRICS_WINDOW + 1):
                d = day - timedelta(days=k)
                if first <= d <= span[1]:
                    need.setdefault(symbol, set()).add(d)
    try:
        absent = {n for names in json.loads((shared / lab.ba.MISSING_FILENAME).read_text()).values() for n in names}
    except (OSError, ValueError):
        absent = set()
    spans: list[list[str]] = []
    counts = {"symbol_days": 0, "in_shared_root": 0, "absent_in_shared_root": 0, "to_fetch": 0}
    for symbol in sorted(need):
        folder = shared / lab.ba.METRICS / symbol
        on_disk = {p.name for p in folder.glob("*.zip")} if folder.exists() else set()
        wanted = []
        for d in sorted(need[symbol]):
            name = lab.ba.daily_name(symbol, lab.ba.METRICS, d)
            counts["symbol_days"] += 1
            if name in on_disk:
                counts["in_shared_root"] += 1
            elif name in absent:
                counts["absent_in_shared_root"] += 1
            else:
                wanted.append(d)
        counts["to_fetch"] += len(wanted)
        for d in wanted:
            last = spans[-1] if spans else None
            if (last is not None and last[0] == symbol and date.fromisoformat(last[2]) + timedelta(days=1) == d
                    and last[2][:7] == d.isoformat()[:7]):
                last[2] = d.isoformat()
            else:
                spans.append([symbol, d.isoformat(), d.isoformat()])
    return {"decisions": len(decisions), "first_decision": decisions[0].isoformat() if decisions else None,
            "window_days": LOWER_METRICS_WINDOW, "first_metrics_day": METRICS_FIRST_DAY.isoformat(),
            "held_symbols": sorted(need), **counts, "spans": spans}


def lower_metrics_build(cache: Path, *, say: Callable[[str], None] = print, root: str = LOWER_METRICS_ROOT,
                        daily: str = LOWER_METRICS_DAILY, last: date | None = None) -> int:
    """Host only, values and no returns: each held coin's daily positioning values from the zips of both roots (the
    shared one read, never written), into :data:`LOWER_METRICS_DAILY`. One file per coin the plan names.

    ``root`` and ``daily`` name another tier's own pair (round 121); ``last`` leaves out every day after it, so a
    file of the shared root past a span's end (the reserved span from 2026-10-01) is never read into a value."""
    plan = json.loads((cache / root / LOWER_METRICS_PLAN).read_text())
    out_dir = cache / "derived" / daily
    out_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for symbol in plan["held_symbols"]:
        paths: dict[str, Path] = {}
        for tree in (cache / "archive-metrics", cache / root):
            folder = tree / lab.ba.METRICS / symbol
            for path in sorted(folder.glob("*.zip")) if folder.exists() else []:
                paths.setdefault(path.name, path)
        lines = []
        for name in sorted(paths):
            try:
                day = date.fromisoformat(Path(name).stem[-10:])
            except ValueError:
                continue
            if last is not None and day > last:
                continue
            values = lab.ms.daily_values(lab.ba.read_metrics_zip(paths[name]), day)
            lines.append(json.dumps([day.isoformat(), *(values[c] for c in lab.ms.COLUMNS)]))
        (out_dir / f"{symbol}.jsonl").write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        written += len(lines)
    say(f"built {written} symbol-day(s) for {len(plan['held_symbols'])} coin(s) under {out_dir}")
    return written


def tree_digest(root: Path) -> dict[str, Any]:
    """A digest of every file under ``root``: relative path and bytes, in path order."""
    import hashlib
    h, files = hashlib.sha256(), 0
    for path in sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []:
        h.update(str(path.relative_to(root)).encode() + b"\0")
        h.update(path.read_bytes())
        files += 1
    return {"files": files, "sha256": h.hexdigest()}


def shared_metrics_digest(cache: Path) -> dict[str, Any]:
    """What M04's screen and the forward panel read and fetch into: the shared root and the shared daily file."""
    return {"archive-metrics": tree_digest(cache / "archive-metrics"),
            "derived/metrics-daily": tree_digest(cache / "derived" / "metrics-daily")}


def lower_metrics_seal(cache: Path, before: Mapping[str, Any], *, root_name: str = LOWER_METRICS_ROOT,
                       daily: str = LOWER_METRICS_DAILY) -> dict[str, Any]:
    """Host only. The fetch is complete when every planned day is on disk in either root or answered absent, the
    shared root and the shared daily file are byte-identical to ``before``, and every held coin has a daily file.
    Only then is :data:`LOWER_METRICS_COMPLETE` written; without it no command reads positioning on this tier.
    ``root_name`` and ``daily`` name another tier's own pair (round 121)."""
    root = cache / root_name
    plan = json.loads((root / LOWER_METRICS_PLAN).read_text())
    absent: set[str] = set()
    for missing in (root / lab.ba.MISSING_FILENAME, cache / "archive-metrics" / lab.ba.MISSING_FILENAME):
        try:
            absent |= {n for names in json.loads(missing.read_text()).values() for n in names}
        except (OSError, ValueError):
            pass
    open_days = 0
    for symbol, first, last in plan["spans"]:
        d = date.fromisoformat(first)
        while d <= date.fromisoformat(last):
            name = lab.ba.daily_name(symbol, lab.ba.METRICS, d)
            if not (root / lab.ba.METRICS / symbol / name).exists() and name not in absent:
                open_days += 1
            d += timedelta(days=1)
    now = shared_metrics_digest(cache)
    unbuilt = [s for s in plan["held_symbols"] if not (cache / "derived" / daily / f"{s}.jsonl").exists()]
    problems = ([f"{open_days} planned day(s) neither on disk nor answered absent"] if open_days else []) + \
        [f"{k} changed since the fetch began" for k in now if now[k] != before.get(k)] + \
        ([f"{len(unbuilt)} held coin(s) without a daily file"] if unbuilt else [])
    report = {"open_days": open_days, "shared": now, "before": dict(before), "unbuilt": len(unbuilt), "problems": problems}
    marker = root / LOWER_METRICS_COMPLETE
    if problems:
        marker.unlink(missing_ok=True)
    else:
        marker.write_text(json.dumps({**report, "sealed": True}, indent=1, sort_keys=True))
    return report


def lower_positioning_market(cache: Path, span: tuple[date, date] = SPAN, *, root: str = LOWER_METRICS_ROOT,
                             daily: str = LOWER_METRICS_DAILY) -> xsb.Market | None:
    """The market cut at the span's end with ranks 101+'s own positioning values attached, and nothing else: None
    unless the fetch was sealed. The shared daily file is never attached here, so a coin's values never depend on
    whether it was about to join the top hundred. ``root`` and ``daily`` name another tier's own pair (round 121)."""
    if not (cache / root / LOWER_METRICS_COMPLETE).exists():
        return None
    held = lab.hold(cache, span, attach=False)
    if held is None:
        return None
    folder = cache / "derived" / daily
    metrics: dict[str, dict[date, dict[str, float | None]]] = {}
    for path in sorted(folder.glob("*.jsonl")):
        days = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                day = date.fromisoformat(row[0])
                if day <= span[1]:
                    days[day] = dict(zip(lab.ms.COLUMNS, row[1:]))
        metrics[path.stem] = days
    held.metrics = metrics
    return held


def leverage_market(cache: Path, tiers: str, span: tuple[date, date] = SPAN) -> xsb.Market | None:
    """Section 97's market for R1's doors. ``upper``: the bars, funding and trade flow, the shared positioning values
    and the hourly values (the kin of the two upper tiers). ``lower``: ranks 101+'s own sealed positioning values
    (:func:`lower_positioning_market`, never the shared file) with the trade flow. None when a piece is missing,
    including no hourly value on ``upper``: an unread kin would look like a passed door."""
    if tiers == "lower":
        held = lower_positioning_market(cache, span)
        return None if held is None else lab.attach_trade_flow(held, cache / "archive", span)
    held = lab.hold(cache, span, attach=False, flow=True)
    daily = lab.ms.load_daily(cache)
    if held is None or not daily:
        return None
    held.metrics = {s: {d: v for d, v in days.items() if d <= span[1]} for s, days in daily.items()}
    lab.attach_hourly(held, cache / "archive", span)
    return held if getattr(held, "hourly_values", None) else None


LEVERAGE_REPRO_NAME = "price_delay_30"      # the upper tiers' check: round 68's doors as recorded (section 86)


def leverage_reproduce(market: xsb.Market, tiers: str, recorded: Mapping[str, Any],
                       span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Section 97.6's first door: the same code must give a recorded reading before R1 is read. ``upper``: round
    68's coverage and overlap of the price delay (``hourly68b/doors.json``), every registered kin, both tiers.
    ``lower``: round 45's coverage of this tier's positioning variables (``pos45/counts.json``)."""
    differ: list[list[Any]] = []
    compared = 0

    def same(where: list[Any], was: Any, now: Any) -> None:
        nonlocal compared
        compared += 1
        if was != now:
            differ.append([*where, was, now])
    if tiers == "lower":
        rows = recorded.get("coverage") or {}
        registered = lab.variables()
        again = lower_coverage(market, {n: registered[n] for n in rows if n in registered}, span)
        for name, row in rows.items():
            for key, was in row.items():
                same([name, key], was, (again.get(name) or {}).get(key))
    else:
        rec = recorded.get(LEVERAGE_REPRO_NAME) or {}
        days, members = lab.decisions(span, lab.HORIZONS[0]), lab.tier_members(market, span)
        first = recorded.get("first_decision")
        cover = lab.hv.coverage(market, LEVERAGE_REPRO_NAME, members,
                                [d for d in days if first is not None and d >= date.fromisoformat(first)])
        registered = lab.variables()
        kin = {t: tuple(k for k in ((rec.get("overlap") or {}).get("tiers") or {}).get(t, {}).get("kin", {}) if k in registered)
               for t in lab.TIERS}
        plan = {t: [(d, members[t].get(date(d.year, d.month, 1), ())) for d in days] for t in lab.TIERS}
        over = lab.tier_overlap(market, lab.hv.reader(LEVERAGE_REPRO_NAME), plan, kin)
        for t in lab.TIERS:
            for key, was in ((rec.get("coverage") or {}).get(t) or {}).items():
                same([t, "coverage", key], was, cover[t].get(key))
            for k in kin[t]:
                same([t, k], rec["overlap"]["tiers"][t]["kin"][k], over[t]["kin"][k])
    return {"same": compared > 0 and not differ, "compared": compared, "differ": differ[:20]}


def leverage_doors(market: xsb.Market, tiers: str, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Section 97's three input-only doors for R1 (``signal_lab.R1``) on the two upper tiers or on ranks 101+:
    coverage (section 57.3's rule on the upper tiers, from the first decision whose window can hold
    ``R1_FILLED_DAYS`` days of positioning values; :func:`lower_coverage` on ranks 101+), overlap with each tier's kin
    read per tier (section 97.5) and rank persistence (not judged). Reads no return."""
    read, days = lab.OI_TURNOVER, lab.decisions(span, lab.HORIZONS[0])
    if tiers == "lower":
        tier = lower_sweep_tier(market, span)
        cover = lower_coverage(market, {lab.R1: ("positioning", read)}, span, tier=tier)[lab.R1]
        start = None if cover["start"] is None else date.fromisoformat(cover["start"]) - timedelta(days=7)
        plan = {LOWER_NAME: [(d, tier.members(d)) for d in days if start is not None and d >= start]}
        coverage_pass = {LOWER_NAME: cover["stop"] is None}
        coverage = {LOWER_NAME: cover}
        head: dict[str, Any] = {"first_decision": plan[LOWER_NAME][0][0].isoformat() if plan[LOWER_NAME] else None}
    else:
        first = lab.first_value_day(market)
        full = [d for d in days if first is not None and d - timedelta(days=lab.R1_FILLED_DAYS - 1) >= first]
        members = lab.tier_members(market, span)
        plan = {t: [(d, members[t].get(date(d.year, d.month, 1), ())) for d in full] for t in lab.TIERS}
        coverage = lab.hv.coverage(market, lab.R1, members, full, read=read)
        coverage_pass = {t: all(coverage[t][k] is not None and coverage[t][k] >= lab.COVERAGE_MIN
                                for k in ("share", "share_out_next_month")) for t in lab.TIERS}
        head = {"first_value_day": None if first is None else first.isoformat(),
                "first_decision": full[0].isoformat() if full else None}
    kin = {t: lab.leverage_kin(t) for t in plan}
    overlap = lab.tier_overlap(market, read, plan, kin)
    return {"candidate": lab.R1, "tiers_read": tiers, "decisions": len(days), **head,
            "decisions_read": {t: len(rows) for t, rows in plan.items()}, "coverage": coverage,
            "coverage_floor": lab.COVERAGE_MIN, "overlap": overlap, "overlap_max": lab.OVERLAP_MAX,
            "persistence": lab.tier_persistence(market, read, plan),
            "doors_pass_by_tier": {t: coverage_pass[t] and overlap[t]["passes"] for t in plan}}


def lower_metrics_agree(cache: Path, market: xsb.Market) -> dict[str, Any]:
    """Every symbol-day in both the shared daily file and this tier's must carry the same values (one zip, one
    reading). The shared file is read here and nowhere else in this round."""
    shared = lab.ms.load_daily(cache)
    both = differ = 0
    for symbol, days in market.metrics.items():
        other = shared.get(symbol) or {}
        for day, values in days.items():
            if day in other:
                both += 1
                differ += other[day] != values
    return {"shared_symbol_days": both, "differ": differ}


# Round 46 (section 64): the spot group on ranks 101+, from a fetch of its own. The shared spot root is what the forward
# panel's S01 reads and fetches into (and its fetch rewrites served.json with its own pairs), so nothing here writes it.
LOWER_SPOT_ROOT = "archive-spot-lower"
LOWER_SPOT_PLAN = "plan.json"
LOWER_SPOT_SERVED = "served.json"                # each asked pair's archive listing, as YYYY-MM
LOWER_SPOT_COMPLETE = "complete.json"


def _spot_months(root: Path) -> dict[str, set[str]]:
    """Each pair's monthly spot files under one root, as ``YYYY-MM`` (the shared root's reader, for any root)."""
    folder = root / lab.sp.KLINES
    out: dict[str, set[str]] = {}
    for pair in sorted(p for p in folder.iterdir() if p.is_dir()) if folder.exists() else []:
        months = {lab.ba._month_of(path.name) for path in pair.glob("*.zip")}
        out[pair.name] = {f"{m[0]:04d}-{m[1]:02d}" for m in months if m}
    return out


def lower_spot_plan(market: xsb.Market, cache: Path, listing: set[str], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The spot months the spot group reads on ranks 101+: for every weekly decision, every held coin with a spot pair,
    the calendar months touched by the :data:`LOWER_METRICS_WINDOW` days before it (from the coin's first bar). Months
    already in the shared spot root are not asked again. Reads file names, the spot symbol list and bars only."""
    tier = LowerTier(market, span)
    decisions = [d for d in sundays(span) if span[0] <= d <= span[1]]
    need: dict[str, set[str]] = {}
    held, no_pair = set(), set()
    for day in decisions:
        for symbol in tier.at(day)[0]:
            held.add(symbol)
            link = lab.sp.pair_of(symbol, listing)
            if link is None:
                no_pair.add(symbol)
                continue
            first = min(market.bars[symbol])
            for k in range(LOWER_METRICS_WINDOW + 1):
                d = day - timedelta(days=k)
                if first <= d <= span[1]:
                    need.setdefault(link[0], set()).add(f"{d:%Y-%m}")
    shared = _spot_months(cache / lab.sp.SPOT_DIR)
    pairs = {pair: {"months": sorted(months), "to_ask": sorted(months - shared.get(pair, set()))}
             for pair, months in sorted(need.items())}
    counts = {"pair_months": sum(len(b["months"]) for b in pairs.values()),
              "to_ask": sum(len(b["to_ask"]) for b in pairs.values())}
    counts["in_shared_root"] = counts["pair_months"] - counts["to_ask"]
    return {"decisions": len(decisions), "first_decision": decisions[0].isoformat() if decisions else None,
            "window_days": LOWER_METRICS_WINDOW, "held_symbols": sorted(held), "no_pair_symbols": sorted(no_pair),
            "pairs_asked": sum(1 for b in pairs.values() if b["to_ask"]), **counts, "pairs": pairs}


def lower_spot_fetch(cache: Path, *, fetcher: Callable[..., Any] = lab.ba.fetch_monthly,
                     lister: Callable[..., Any] = lab.ba.listing, quiet: Callable[[], bool] | None = None,
                     say: Callable[[str], None] = print) -> int:
    """Host only. Per pair with months to ask: its archive listing (written to :data:`LOWER_SPOT_SERVED` before
    anything is fetched, so a listing that fails is an error, never "not served"), then every month the listing holds
    between the first and last asked month. A range fetch may also keep months the plan did not ask for (between
    them, or held in the shared root too); the seal counts asked months only. Stops inside 07:30 - 09:00 UTC."""
    from datetime import datetime, timezone

    from scripts.research import funding_basis_refresh as fbr

    quiet = quiet or (lambda: fbr.in_quiet(datetime.now(timezone.utc)))
    root = cache / LOWER_SPOT_ROOT
    plan = json.loads((root / LOWER_SPOT_PLAN).read_text())
    served_path = root / LOWER_SPOT_SERVED
    served: dict[str, list[str]] = json.loads(served_path.read_text()) if served_path.exists() else {}
    total = {"kept": 0, "present": 0, "missing": 0}
    asked = [(pair, body["to_ask"]) for pair, body in sorted(plan["pairs"].items()) if body["to_ask"]]
    for number, (pair, months) in enumerate(asked, 1):
        if quiet():
            say("HALTED: inside the quiet window 07:30-09:00 UTC; rerun the same command after 09:00 UTC")
            return EXIT_BLOCKED
        _, keys = lister(lab.ba.monthly_folder(lab.sp.KLINES, pair, "spot"))
        served[pair] = sorted({f"{m[0]:04d}-{m[1]:02d}" for m in (lab.ba._month_of(k.rsplit("/", 1)[-1]) for k in keys
                                                                if k.endswith(".zip")) if m})
        served_path.write_text(json.dumps(served, indent=0, sort_keys=True))
        lo = date.fromisoformat(months[0] + "-01")
        last = date.fromisoformat(months[-1] + "-01")
        hi = date(last.year + (last.month == 12), last.month % 12 + 1, 1) - timedelta(days=1)
        tally = fetcher(root, kind=lab.sp.KLINES, symbols=[pair], start=lo, end=hi, market="spot")[pair]
        for key in total:
            total[key] += tally[key]
        if number % 20 == 0:
            say(f"[{number}/{len(asked)}] {pair}: total {total}")
    say(f"FETCH_DONE {json.dumps({'pairs': len(asked), **total})}")
    return EXIT_OK


def shared_spot_digest(cache: Path) -> dict[str, Any]:
    """What the forward panel's S01 and the other spot readers read and fetch into: the shared spot root and its
    served list."""
    return {"archive-spot": tree_digest(cache / lab.sp.SPOT_DIR), "derived/spot-share": tree_digest(lab.sp.derived_dir(cache))}


def lower_spot_seal(cache: Path, before: Mapping[str, Any]) -> dict[str, Any]:
    """Host only. Complete when every asked month is on disk in either root or absent from that pair's own listing,
    every asked pair has a listing, a pair's listing holds every month the shared served list recorded for it, and
    the shared spot root and its served list are byte-identical to ``before``. Only then is
    :data:`LOWER_SPOT_COMPLETE` written; without it no command reads spot on this tier."""
    root = cache / LOWER_SPOT_ROOT
    plan = json.loads((root / LOWER_SPOT_PLAN).read_text())
    try:
        served = json.loads((root / LOWER_SPOT_SERVED).read_text())
    except (OSError, ValueError):
        served = {}
    old = lab.sp.read_served(cache) or {}
    lower, shared = _spot_months(root), _spot_months(cache / lab.sp.SPOT_DIR)
    open_months, not_served, unlisted = 0, 0, set()
    for pair, body in plan["pairs"].items():
        for month in body["to_ask"]:
            if month in lower.get(pair, set()) or month in shared.get(pair, set()):
                continue
            if pair not in served:
                unlisted.add(pair)
            elif month in served[pair]:
                open_months += 1
            else:
                not_served += 1
    shrank = sorted(p for p in served if p in old and not set(old[p]) <= set(served[p]))
    now = shared_spot_digest(cache)
    problems = ([f"{open_months} asked month(s) served but not on disk"] if open_months else []) + \
        ([f"{len(unlisted)} asked pair(s) without a listing"] if unlisted else []) + \
        ([f"{len(shrank)} pair(s) whose listing lacks a month the shared served list holds"] if shrank else []) + \
        [f"{k} changed since the fetch began" for k in now if now[k] != before.get(k)]
    report = {"open_months": open_months, "not_served": not_served, "unlisted": sorted(unlisted), "shrank": shrank,
              "shared": now, "before": dict(before), "problems": problems}
    marker = root / LOWER_SPOT_COMPLETE
    if problems:
        marker.unlink(missing_ok=True)
    else:
        marker.write_text(json.dumps({**report, "sealed": True}, indent=1, sort_keys=True))
    return report


def lower_spot_market(cache: Path, span: tuple[date, date] = SPAN) -> xsb.Market | None:
    """The market cut at the span's end with the spot bars of both roots attached (one archive file, one set of bars),
    and nothing else: None unless the fetch was sealed. After the seal every month a held coin's window reads is on
    disk or not served, so a coin's value does not depend on whether it was about to join the top hundred."""
    if not (cache / LOWER_SPOT_ROOT / LOWER_SPOT_COMPLETE).exists():
        return None
    held = lab.hold(cache, span, attach=False)
    try:
        listing = set(json.loads((cache / lab.sp.SPOT_DIR / lab.ba.SYMBOLS_FILENAME).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        listing = set()
    if held is None or not listing:
        return None
    bars: dict[str, dict[date, Any]] = {}
    for root in (cache / lab.sp.SPOT_DIR, cache / LOWER_SPOT_ROOT):
        for pair, days in xsb.load_market(root, funding=False).bars.items():
            bars.setdefault(pair, {}).update(days)
    files: dict[str, set[str]] = {}
    for root in (cache / lab.sp.SPOT_DIR, cache / LOWER_SPOT_ROOT):
        for pair, months in _spot_months(root).items():
            files.setdefault(pair, set()).update(months)
    return lab.sp.attach(held, xsb.Market(bars=bars, funding={}), listing, span[1], files)


def lower_spot_flow_market(cache: Path, span: tuple[date, date] = SPAN) -> xsb.Market | None:
    """Ranks 101+'s spot market (:func:`lower_spot_market`, sealed by round 46) with the spot pairs' trade flow of
    both roots attached (section 67). None unless that fetch was sealed."""
    held = lower_spot_market(cache, span)
    return None if held is None else lab.attach_spot_flow(held, [cache / lab.sp.SPOT_DIR, cache / LOWER_SPOT_ROOT], span[1])


def lower_spot_agree(cache: Path) -> dict[str, Any]:
    """Every pair-day in both spot roots must carry the same bar (one archive file, one reading)."""
    shared = xsb.load_market(cache / lab.sp.SPOT_DIR, funding=False).bars
    both = differ = 0
    for pair, days in xsb.load_market(cache / LOWER_SPOT_ROOT, funding=False).bars.items():
        other = shared.get(pair) or {}
        for day, bar in days.items():
            if day in other:
                both += 1
                differ += other[day] != bar
    return {"shared_pair_days": both, "differ": differ}


def sealed_roots_digest(cache: Path) -> dict[str, Any]:
    """Every root a sealed or shared reading stands on, beside each other: M04's and the forward panel's metrics
    root and daily file, and round 45's root and daily file (its completion marker included)."""
    return {**shared_metrics_digest(cache), LOWER_METRICS_ROOT: tree_digest(cache / LOWER_METRICS_ROOT),
            f"derived/{LOWER_METRICS_DAILY}": tree_digest(cache / "derived" / LOWER_METRICS_DAILY)}


def top_account_build(cache: Path, *, say: Callable[[str], None] = print) -> dict[str, Any]:
    """Host only, values and no returns (section 66). Each coin's daily top-trader accounts long share: for the top
    tiers from the shared metrics root alone, as their positioning values are; for ranks 101+ from both roots, for
    the coins round 45's plan holds, as its daily file is. Every zip is read, never written; the roots under
    :func:`sealed_roots_digest` must hash the same after as before, or the report names them."""
    before = sealed_roots_digest(cache)
    shared = cache / "archive-metrics" / lab.ba.METRICS
    held = json.loads((cache / LOWER_METRICS_ROOT / LOWER_METRICS_PLAN).read_text())["held_symbols"]
    jobs = [(lab.ACCOUNTS_DAILY, sorted(p.name for p in shared.iterdir() if p.is_dir()), (cache / "archive-metrics",)),
            (lab.ACCOUNTS_DAILY_LOWER, held, (cache / "archive-metrics", cache / LOWER_METRICS_ROOT))]
    written = {}
    for folder, symbols, roots in jobs:
        out_dir = cache / "derived" / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        count = 0
        for symbol in symbols:
            paths: dict[str, Path] = {}
            for root in roots:
                where = root / lab.ba.METRICS / symbol
                for path in sorted(where.glob("*.zip")) if where.exists() else []:
                    paths.setdefault(path.name, path)
            lines = []
            for name in sorted(paths):
                try:
                    day = date.fromisoformat(Path(name).stem[-10:])
                except ValueError:
                    continue
                lines.append(json.dumps([day.isoformat(), lab.accounts_value(lab.ba.read_metrics_zip(paths[name]), day)]))
            (out_dir / f"{symbol}.jsonl").write_text("".join(line + "\n" for line in lines), encoding="utf-8")
            count += len(lines)
        written[folder] = {"coins": len(symbols), "symbol_days": count}
        say(f"built {count} symbol-day(s) for {len(symbols)} coin(s) under {out_dir}")
    after = sealed_roots_digest(cache)
    return {"written": written, "before": before, "after": after,
            "moved": [k for k in after if after[k] != before.get(k)]}


FAMILY_READERS = {"top30": "sweep_reading", "rank31_100": "tier_sweep_reading", "rank101_liquid": "lower_sweep_reading"}


def recorded_family_check(recorded: Mapping[str, Any], again: Mapping[str, Any]) -> list[str]:
    """Where a reading of the recorded books alone differs from the recorded reading: each top-level key both hold
    (``all`` and ``skipped`` aside), and each recorded row on the keys the reading function writes."""
    def rows_differ(old_rows: Sequence[Mapping[str, Any]], new_rows: Sequence[Mapping[str, Any]]) -> bool:
        old = {r["variable"]: r for r in old_rows}
        return set(old) != {r["variable"] for r in new_rows} or any(
            any(old[r["variable"]].get(k) != v for k, v in r.items()) for r in new_rows)

    out = []
    for k in again:
        if k not in recorded or k in ("all", "skipped"):
            continue
        listed = isinstance(again[k], list) and all(isinstance(r, Mapping) and "variable" in r for r in again[k])
        if (rows_differ(recorded[k], again[k]) if listed else again[k] != recorded[k]):
            out.append(k)
    rows = {r["variable"]: r for r in recorded.get("all", [])}
    for row in again.get("all", []):
        old = rows.get(row["variable"])
        if old is None or any(old.get(k) != v for k, v in row.items()):
            out.append(f"row {row['variable']}")
    return out


def pick_names(names: Mapping[str, tuple[str, lab.Variable]], requested: str | None) -> dict[str, tuple[str, lab.Variable]]:
    """Section 69: a sweep builds only the named books of its groups, so a book the registration did not choose is
    never built (and its return never printed). No list keeps every book; a name the groups do not hold refuses."""
    if requested is None:
        return dict(names)
    wanted = [n for n in requested.split(",") if n]
    unknown = sorted(set(wanted) - set(names))
    if not wanted or unknown:
        raise ValueError(f"--names must list books of the chosen groups; not among them: {unknown or 'empty list'}")
    return {n: v for n, v in names.items() if n in wanted}


def tier_family(tier: str, recorded: Mapping[str, Any], null: Mapping[str, Any], new: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """A tier's sweep family (section 66.3): the recorded reading's rows as the books, read by that tier's own
    function against its own nulls; they must give the recorded reading back before a new book is added, and a new
    book may not carry a recorded name."""
    reader = globals()[FAMILY_READERS[tier]]
    books = {r["variable"]: dict(r) for r in recorded["all"]}
    again = reader(books, null)
    differ = recorded_family_check(recorded, again)
    clash = sorted(set(new) & set(books))
    if differ or clash:
        return {"blocked": True, "differ": differ, "clash": clash}
    if len(books) + len(new) > FAMILY_MAX:
        return {"blocked": True, "over": f"{len(books)} recorded + {len(new)} new books pass the family's cap of {FAMILY_MAX}"}
    return {"blocked": False, "recorded_books": len(books), "new": sorted(new), "reading": reader({**books, **new}, null)}


def lower_sweep_family(recorded: Sequence[Mapping[str, Mapping[str, Any]]],
                       new: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The ranks-101+ sweep family: the recorded books as recorded, then the new ones. A name recorded twice is an
    error; a new book may take the place only of a recorded row that was skipped (never of a book that was read)."""
    family: dict[str, Mapping[str, Any]] = {}
    for books in recorded:
        for name, body in books.items():
            if name in family:
                raise ValueError(f"{name}: recorded twice")
            family[name] = body
    for name, body in new.items():
        if name in family and not family[name].get("skipped"):
            raise ValueError(f"{name}: a recorded book is never replaced")
        family[name] = body
    if len(family) > FAMILY_MAX:
        raise ValueError(f"{len(family)} books pass the family's cap of {FAMILY_MAX}")
    return family


def lower_map(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]],
              span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The map on this tier alone, against the random variables on this tier alone: its own lines, so the lines of
    the two mapped tiers are never recomputed. A variable under the coverage floor is not mapped; a lead on a struck
    variable says so."""
    lower = LowerTier(market, span)
    members = {LOWER_NAME: lambda day: lower.at(day)[0]}
    coverage = lower_coverage(market, names, span,
                              tier=TierSweep(market, span, members=members[LOWER_NAME], name=LOWER_NAME))
    kept = {n: v for n, v in names.items() if not coverage[n]["stop"]}
    real = lab.grid(market, kept, span, members=members)
    random_cells = lab.grid(market, lab.controls(), span, members=members)
    against = lab.chance(random_cells["cells"])
    before = lab.chance(lab.earlier_control_cells(random_cells["cells"]))
    before_shapes = lab.chance(lab.earlier_control_cells(random_cells["cells"], lab.CONTROLS_BEFORE_SHAPES))
    before_windows = lab.chance(lab.earlier_control_cells(random_cells["cells"], lab.CONTROLS_BEFORE_WINDOWS))
    before_hourly = lab.chance(lab.earlier_control_cells(random_cells["cells"], lab.CONTROLS_BEFORE_HOURLY))
    leads = lab.candidates(real, against, cap=None)        # every cell that meets the rule: struck ones are named, not counted
    leads["leads"] = [{**c, "no_book": lab.no_book(c["variable"], c["tier"])} for c in leads["leads"]]
    return {"tier": LOWER_NAME, "coverage": coverage, "not_mapped": {n: coverage[n]["stop"] for n in names if n not in kept},
            "chance": against, "chance_before_spot_flow": before, "chance_before_shapes": before_shapes,
            "chance_before_windows": before_windows, "chance_before_hourly": before_hourly,
            "excess": lab.excess(real["cells"], against), "candidates": leads,
            "spread_candidates": lab.spread_candidates(real, against), "dropped": real["dropped"],
            "variables": real["variables"], "cells": real["cells"]}


def lower_axes(market: xsb.Market, names: Mapping[str, tuple[str, lab.Variable]], recorded: Mapping[str, Any],
               span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The per-variable axis check on this tier (round 57, section 75), for the variables the map read here. No axis
    check was ever recorded on this tier, so the door is the map: the weekly series must give every one-week cell of
    ``recorded`` (that group's map file) back, by members, values and the top thirty's labels on this market. Until
    they do, no count is computed. A struck variable is checked like the rest and named; it gives no book."""
    lower = LowerTier(market, span)
    members = {LOWER_NAME: lambda day: lower.at(day)[0]}
    coverage = lower_coverage(market, names, span,
                              tier=TierSweep(market, span, members=members[LOWER_NAME], name=LOWER_NAME))
    kept = {n: v for n, v in names.items() if not coverage[n]["stop"]}
    # Round 59 (section 77): ``names`` may be some of the group's variables (``--names``); the door is then the map's
    # cells of those variables, and a named variable the map did not read refuses.
    cells = [c for c in recorded.get("cells", ()) if c["variable"] in names]
    mapped = sorted({c["variable"] for c in cells})
    if recorded.get("tier") != LOWER_NAME or not kept or sorted(kept) != mapped:
        return {"refused": "the variables read here are not the recorded map's", "read": sorted(kept), "mapped": mapped}
    days, series = lab.ic_series(market, kept, span, members=members)
    labels = lab.scenario_labels(market, lab.tier_members(market, span)["top30"], days, span)
    rebuilt = lab.weekly_cells(days, series, labels)
    differ = lab.weekly_cells_differ(rebuilt, cells)
    if differ:
        return {"refused": "the weekly series do not give the recorded map's one-week cells", "differ": differ[:20],
                "cells_differ": len(differ)}
    return {"door": {"one_week_cells_equal": len(rebuilt), "recorded_map_measured_at": recorded.get("measured_at")},
            "struck": {n: reason for n in kept if (reason := lab.no_book(n, LOWER_NAME))},
            **lab.axis_by_variable(market, kept, span, members=members)}


# --- L19: the open-interest flush book (round 15, hypothesis H-O1) -------------------------------------------------------

FLUSH_SPAN = lab.ms.DEV_LONG               # the positioning files begin in 2022 for all but a few coins
FLUSH_OI = -0.10                           # the open interest at the day's close against the close before, at or under this
FLUSH_MOVE = -0.05                         # and the coin's own close against the close before, at or under this
FLUSH_CLOSING_HOUR = 23                    # the day's last positioning row must be stamped this hour, or the day has no value
FLUSH_HOLD_DAYS = 3                        # bought at the next open and held this many days (round 10's 72 hours)
FLUSH_BETA_DAYS = 60
FLUSH_NEIGHBOURS = 3                       # the matched placebo draws among this many members nearest in the day's move
FLUSH_PLACEBOS = 300
FLUSH_CADENCE = "S-REV"                    # only its daily cadence is used
FLUSH_WIDE = 10                            # members flushing on one day at or over this: the day is the market's, no event is taken
FLUSH_MIN_EVENT_DAYS = 30                  # days with an event over the span, or nothing is measured (round 10's number)
FLUSH_MIN_EVENT_DAYS_A_YEAR = 10           # and in each year of the span
FLUSH_MIN_KNOWN = 0.9                      # of each year's member coin-days must have the open interest of both closes
FLUSH_MAX_NO_PLACEBO = 0.1                 # of the events may be without a placebo coin, of either kind


class Flushes:
    """Per day, read from that day and earlier: the month's top thirty but the hedge coin, each with the change in
    its open interest from close to close and its own move; the events (both at or past their thresholds, on a day
    that is not the market's); and the coins a book holds the next day (an event is held :data:`FLUSH_HOLD_DAYS`
    days)."""

    def __init__(self, market: xsb.Market, span: tuple[date, date] = FLUSH_SPAN) -> None:
        self.market = market
        self.monthly = monthly_members(market, span)
        self._read: dict[date, dict[str, tuple[float | None, float | None]]] = {}

    def read(self, day: date) -> dict[str, tuple[float | None, float | None]]:
        if day not in self._read:
            metrics, before = getattr(self.market, "closing_oi", {}), day - timedelta(days=1)
            out: dict[str, tuple[float | None, float | None]] = {}
            for symbol in self.monthly.get(date(day.year, day.month, 1), ()):
                if symbol == HEDGE:
                    continue
                days, bars = metrics.get(symbol) or {}, self.market.bars.get(symbol) or {}
                now, then = days.get(day), days.get(before)
                a, b = bars.get(day), bars.get(before)
                out[symbol] = (None if now is None or not then else now / then - 1,
                               None if a is None or b is None or b.close <= 0 else a.close / b.close - 1)
            self._read[day] = out
        return self._read[day]

    def flushed(self, day: date) -> tuple[str, ...]:
        return tuple(s for s, (change, move) in self.read(day).items()
                     if change is not None and move is not None and change <= FLUSH_OI and move <= FLUSH_MOVE)

    def events(self, day: date) -> tuple[str, ...]:
        """The day's flushed coins, or none on a day so many flush that it is the market's (round 10's ground)."""
        flushed = self.flushed(day)
        return flushed if len(flushed) < FLUSH_WIDE else ()

    def partner(self, symbol: str, day: date, seed: str, *, matched: bool) -> str | None:
        """The member a placebo holds in place of an event's coin: one whose open interest is known that day and
        that is not an event. ``matched`` draws among the :data:`FLUSH_NEIGHBOURS` nearest in the day's move: a coin
        that fell as much while its open interest stayed."""
        read, events = self.read(day), set(self.events(day))
        others = sorted(s for s, (change, move) in read.items() if s not in events and change is not None and move is not None)
        if matched and others and symbol in read:
            own = read[symbol][1]
            others = sorted(others, key=lambda s: (abs(read[s][1] - own), s))[:FLUSH_NEIGHBOURS]
        return random.Random(f"{seed}:{symbol}:{day.isoformat()}").choice(others) if others else None

    def names(self, day: date, placebo: str | None = None, *, matched: bool = False) -> list[str]:
        out: list[str] = []
        for back in range(FLUSH_HOLD_DAYS):
            at = day - timedelta(days=back)
            for symbol in self.events(at):
                name = symbol if placebo is None else self.partner(symbol, at, placebo, matched=matched)
                if name is not None:
                    out.append(name)
        return sorted(set(out))


def flush_book(flushes: Flushes, placebo: str | None = None, *, matched: bool = False,
               hedged: bool = True) -> Callable[..., dict[str, float]]:
    """L19: every coin with an event in the last :data:`FLUSH_HOLD_DAYS` days bought in equal weights under L15's
    cap, the hedge coin sold against their summed beta."""
    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        betas = {s: beta for s in flushes.names(day, placebo, matched=matched)
                 if (beta := bs._beta(market, s, day, FLUSH_BETA_DAYS)) is not None}
        return deep_basket(betas, betas, hedged=hedged)
    return weights


def flush_counts(market: xsb.Market, span: tuple[date, date] = FLUSH_SPAN, *,
                 crash_days: Iterable[date] = ()) -> dict[str, Any]:
    """What the flush book would stand on, with nothing after an event in it: events and the days they fall on, the
    days left out as the market's, how much of the universe has its open interest on file, whether a placebo can be
    drawn, and how many events fall on round 10's event days (``crash_days``) or the day after."""
    flushes = Flushes(market, span)
    crashes = {d + timedelta(days=k) for d in crash_days for k in (0, 1)}
    years: dict[str, dict[str, Any]] = {str(y): {"events": 0, "event_days": 0, "days_with_a_position": 0, "names": [],
                                                 "wide_days": 0, "flushes_on_wide_days": 0,
                                                 "member_coin_days": 0, "known_coin_days": 0}
                                        for y in range(span[0].year, span[1].year + 1)}
    no_plain = no_matched = on_crash = 0
    oi_changes: list[float | None] = []
    moves: list[float | None] = []
    partner_moves: list[float | None] = []     # the day's move of the coin the matched placebo would hold instead
    for day in xsb.held_days(*span):
        row, read, events, flushed = years[str(day.year)], flushes.read(day), flushes.events(day), flushes.flushed(day)
        row["member_coin_days"] += len(read)
        row["known_coin_days"] += sum(1 for change, _ in read.values() if change is not None)
        names = flushes.names(day)
        if names:
            row["days_with_a_position"] += 1
            row["names"].append(len(names))
        if flushed and not events:
            row["wide_days"] += 1
            row["flushes_on_wide_days"] += len(flushed)
        if events:
            row["events"] += len(events)
            row["event_days"] += 1
            on_crash += len(events) if day in crashes else 0
            for symbol in events:
                oi_changes.append(read[symbol][0])
                moves.append(read[symbol][1])
                no_plain += flushes.partner(symbol, day, "counts", matched=False) is None
                alike = flushes.partner(symbol, day, "counts", matched=True)
                no_matched += alike is None
                if alike is not None:
                    partner_moves.append(read[alike][1])
    total = sum(r["events"] for r in years.values())
    event_days = sum(r["event_days"] for r in years.values())
    for row in years.values():
        names = row.pop("names")
        row["names_held_median"] = statistics.median(names) if names else 0
        row["known_share"] = round(row["known_coin_days"] / row["member_coin_days"], 3) if row["member_coin_days"] else None
    thin = [y for y, r in years.items() if r["event_days"] < FLUSH_MIN_EVENT_DAYS_A_YEAR]
    blind = [y for y, r in years.items() if r["known_share"] is None or r["known_share"] < FLUSH_MIN_KNOWN]
    bare = max(no_plain, no_matched) / total if total else 1.0
    crash_share = on_crash / total if total else None
    stops = [text for wrong, text in (
        (event_days < FLUSH_MIN_EVENT_DAYS, "too few days with an event over the span"),
        (bool(thin), "too few days with an event in " + ", ".join(thin)),
        (bool(blind), "too little of the universe has its open interest on file in " + ", ".join(blind)),
        (bare > FLUSH_MAX_NO_PLACEBO, "too many events have no placebo coin to draw"),
        (crash_share is not None and crash_share >= lab.sp.OVERLAP_LIMIT,
         "the events fall on round 10's event days: H-C1 on daily bars, not a reading of its own"),
    ) if wrong]
    return {"events": total, "event_days": event_days, "by_year": years,
            "events_on_crash_days_share": None if crash_share is None else round(crash_share, 3),
            "crash_days_limit": lab.sp.OVERLAP_LIMIT,
            "events_without_a_placebo_share": {"plain": round(no_plain / total, 3) if total else None,
                                               "matched": round(no_matched / total, 3) if total else None},
            "events_signal_median": {"open_interest_change": _median(oi_changes), "day_move": _median(moves)},
            # a decision-day value, not a return after it: whether the matched placebo's coins fell as the events did
            "matched_partner_day_move_median": _median(partner_moves),
            "last_day_in_market": lab.last_day(market).isoformat() if market.bars else None,
            "stop": stops, "returns_computed": False}


def flush_run(market: xsb.Market, span: tuple[date, date] = FLUSH_SPAN, *, placebos: int = FLUSH_PLACEBOS,
              crash_days: Iterable[date] = ()) -> dict[str, Any]:
    """The flush book net of stressed costs, beside the same book on other members and on members that fell as
    much, through rung 2's three conditions and rung 3 over the span the positioning files cover."""
    counts = flush_counts(market, span, crash_days=crash_days)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    flushes = Flushes(market, span)
    stressed = functools.partial(simulate_held, unit_of=listing_unit)

    def read(weigher: Callable[..., dict[str, float]], simulate: Callable[..., Any] = stressed) -> dict[str, Any]:
        report = measure(market, weigher, span, simulate=simulate, cadence=FLUSH_CADENCE)
        years = {str(y): report["years_total_position_pct"].get(str(y), 0.0) for y in range(span[0].year, span[1].year + 1)}
        return {**report, "years_total_position_pct": years, "stability": stability(years)}

    report, bare = read(flush_book(flushes)), read(flush_book(flushes, hedged=False))
    side = ("annual_sharpe", "total_position_annual_pct")
    plain_rows = [tuple(r[k] for k in side) for r in (read(flush_book(flushes, placebo=f"plain:{k}")) for k in range(placebos))]
    alike_rows = [tuple(r[k] for k in side) for r in
                  (read(flush_book(flushes, placebo=f"matched:{k}", matched=True)) for k in range(placebos))]

    def net_mean(rows: Sequence[tuple[float | None, float | None]]) -> float | None:
        kept = [row[1] for row in rows if row[1] is not None]
        return round(statistics.fmean(kept), 2) if kept else None

    rungs = {"2a_entry": report["clears_entry"], "2b_later_years": later_years(report["years_total_position_pct"]),
             "2c_beside_placebos": beside_nulls(report["annual_sharpe"], [row[0] for row in plain_rows]),
             "3_stability": report["stability"]}
    matched = beside_nulls(report["annual_sharpe"], [row[0] for row in alike_rows])
    ladder = bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"] and rungs["2c_beside_placebos"]["passes"]
                  and rungs["3_stability"]["passes"])
    reading = "closed" if not ladder else "not_apart_from_beaten_down_coins" if not matched["passes"] else "passes"
    return {**report, "hypothesis": "H-O1", "logic": "L19", "counts": counts, "rungs": rungs,
            "beside_matched_placebos": matched, "legs": deep_legs(report, bare),
            "placebo_net_total_position_annual_pct_mean": {"plain": net_mean(plain_rows), "matched": net_mean(alike_rows)},
            "without_the_hedge": {k: bare[k] for k in ("annual_sharpe", "total_position_annual_pct", "years_total_position_pct")},
            "at_engine_cost_annual_sharpe": read(flush_book(flushes), simulate_held)["annual_sharpe"],
            "passes": ladder and matched["passes"], "reading": reading}


def closing_oi(folder: Path, symbols: Iterable[str], span: tuple[date, date] = FLUSH_SPAN) -> dict[str, dict[date, float]]:
    """Each symbol's open interest at the day's close: ``sum_open_interest`` on the row of the day's file with the
    latest stamp of that day, when that stamp is at :data:`FLUSH_CLOSING_HOUR` or later. The latest stamp, not the
    file's last row: some files (most of April 2024) are not in time order. Only files dated from the day before the
    span to its last day are opened."""
    first, out = span[0] - timedelta(days=1), {}
    for symbol in sorted(set(symbols)):
        days: dict[date, float] = {}
        for path in sorted((folder / symbol).glob("*.zip")) if (folder / symbol).is_dir() else []:
            try:
                day = date.fromisoformat(path.stem[-10:])
                if not first <= day <= span[1]:
                    continue
                with zipfile.ZipFile(path) as z:
                    rows = list(csv.reader(io.StringIO(z.read(z.namelist()[0]).decode("utf-8"))))
                stamp, raw = max((row[0], row[2]) for row in rows[1:] if len(row) > 2 and row[0][:10] == day.isoformat())
                value = float(raw)
            except (OSError, ValueError, IndexError, zipfile.BadZipFile):
                continue
            if int(stamp[11:13]) >= FLUSH_CLOSING_HOUR and math.isfinite(value) and value > 0:
                days[day] = value
        if days:
            out[symbol] = days
    return out


def crash_days_of(hourly: Hourly, span: tuple[date, date] = FLUSH_SPAN) -> list[date]:
    """The UTC days round 10's events fall on, within ``span``. The events are found over round 10's own span, so
    they are the hours that round measured (an event's place depends on the events before it)."""
    days = {day_of(hour) for hour in crash_events(hourly)}
    return sorted(d for d in days if span[0] <= d <= span[1])


# --- L16: the alt-against-Bitcoin rotation book (round 12, hypothesis H-D1) ----------------------------------------

ROTATION_WINDOW = 28                       # days of the spread's own return that set the side
ROTATION_BETA_DAYS = 60
ROTATION_SHIFT_MARGIN = 8                  # decisions a placebo's shift keeps away from zero, at both ends
ROTATION_MIN_FLIPS = 6                     # over the span: under it the book is a standing bet no shift can be told from
ROTATION_MIN_ACTIVE = 26                   # decisions with a side each of LATER_YEARS needs, or nothing is measured


class Rotation:
    """The side of the alt basket against the hedge coin at each decision, from the spread's own trailing return.

    The signal is read on what could have been held through the window: the top thirty of the month the window
    *begins* in, with the betas of the day it begins. This month's top thirty would not do. A coin enters it on a
    volume surge, which follows a run-up, so its trailing return is high by selection and the sign would lean to
    "alts up" after every refresh."""

    def __init__(self, market: xsb.Market, span: tuple[date, date] = SPAN) -> None:
        self.market = market
        self.monthly = monthly_members(market, span)
        self.days = [d for d in sundays(span) if span[0] - timedelta(days=1) <= d <= span[1]]
        self._signal: dict[date, float | None] = {}
        self._active: list[tuple[date, int]] | None = None
        self._index: dict[date, int] = {}

    def signal(self, day: date) -> float | None:
        if day not in self._signal:
            start = day - timedelta(days=ROTATION_WINDOW)
            rows = [(moved, beta) for s in self.monthly.get(date(start.year, start.month, 1), ()) if s != HEDGE
                    if (moved := xsb.trailing_return(self.market, s, day, ROTATION_WINDOW)) is not None
                    and (beta := bs._beta(self.market, s, start, ROTATION_BETA_DAYS)) is not None]
            ref = xsb.trailing_return(self.market, HEDGE, day, ROTATION_WINDOW)
            self._signal[day] = (None if ref is None or len(rows) < lab.MIN_NAMES else
                                 statistics.fmean(m for m, _ in rows) - statistics.fmean(b for _, b in rows) * ref)
        return self._signal[day]

    def basket(self, members: Sequence[str], day: date) -> dict[str, float]:
        """The coins the book trades at ``day`` (this month's members but the hedge), each with its beta."""
        return {s: beta for s in members
                if s != HEDGE and (beta := bs._beta(self.market, s, day, ROTATION_BETA_DAYS)) is not None}

    def active(self) -> list[tuple[date, int]]:
        """The decisions with a side, in order: a signal that is not zero and enough coins to trade."""
        if self._active is None:
            rows = []
            for day in self.days:
                value = self.signal(day)
                members = self.monthly.get(date(day.year, day.month, 1), ())
                if value and len(self.basket(members, day)) >= lab.MIN_NAMES:
                    rows.append((day, 1 if value > 0 else -1))
            self._active = rows
            self._index = {day: i for i, (day, _) in enumerate(rows)}
        return self._active

    def way(self, day: date, shift: int = 0) -> int:
        """+1 long the alts, -1 short them, 0 flat. With ``shift`` the side is the one the real book took that many
        active decisions later, wrapping round: the same runs in the same order, moved off the returns they led."""
        rows = self.active()
        at = self._index.get(day)
        return 0 if at is None else rows[(at + shift) % len(rows)][1]

    def shifts(self) -> range:
        return range(ROTATION_SHIFT_MARGIN, len(self.active()) - ROTATION_SHIFT_MARGIN + 1)


def rotation_book(rot: Rotation, shift: int = 0, *, hedge: str | None = "beta") -> Callable[..., dict[str, float]]:
    """L16: the month's top thirty but the hedge coin in equal weights on the signal's side, and the hedge coin
    against them: by their summed beta (``"beta"``, the judged book), by the same dollars (``"dollar"``), or not at
    all (None, the alts alone for the leg split)."""
    def weights(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        way, betas = rot.way(day, shift), rot.basket(members, day)
        if not way or len(betas) < lab.MIN_NAMES:
            return {}
        weight = way / len(betas)
        out = dict.fromkeys(sorted(betas), weight)
        if hedge == "beta":
            out[HEDGE] = -weight * sum(betas.values())
        elif hedge == "dollar":
            out[HEDGE] = -float(way)
        return out
    return weights


def rotation_counts(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """What the rotation book would stand on, with no return of the book and no side in it: decisions with a side,
    how often the side turns and how long it lasts. The stop rules are judged here."""
    rot = Rotation(market, span)
    years: dict[str, dict[str, Any]] = {str(y): {"decisions": 0, "active_decisions": 0, "flips": 0, "names": []}
                                        for y in range(span[0].year, span[1].year + 1)}
    for day in rot.days:
        if str(day.year) in years:
            years[str(day.year)]["decisions"] += 1
    runs: list[int] = []
    previous = None
    for day, way in rot.active():
        row = years.get(str(day.year))
        if row is None:
            continue
        row["active_decisions"] += 1
        row["names"].append(len(rot.basket(rot.monthly.get(date(day.year, day.month, 1), ()), day)))
        if way != previous:
            if previous is not None:
                row["flips"] += 1
            runs.append(0)
        runs[-1] += 1
        previous = way
    for row in years.values():
        names = row.pop("names")
        row["names_traded_median"] = statistics.median(names) if names else 0
    flips = sum(row["flips"] for row in years.values())
    thin = [str(y) for y in LATER_YEARS if years.get(str(y), {}).get("active_decisions", 0) < ROTATION_MIN_ACTIVE]
    stops = [text for wrong, text in (
        (bool(thin), "the book has a side at too few decisions in " + ", ".join(thin)),
        (flips < ROTATION_MIN_FLIPS, "the side turns too rarely to be told from a standing bet"),
    ) if wrong]
    return {"decisions": len(rot.days), "active_decisions": len(rot.active()), "flips": flips, "runs": len(runs),
            "run_weeks_median": statistics.median(runs) if runs else 0, "placebo_shifts": len(rot.shifts()),
            "by_year": years, "last_day_in_market": lab.last_day(market).isoformat() if market.bars else None,
            "stop": stops, "returns_computed": False}


def rotation_run(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The rotation book net of stressed costs, beside the same sides shifted in time, through rung 2's three
    conditions and rung 3. A year the book is flat in counts as zero. Refused when the counts say stop."""
    counts = rotation_counts(market, span)
    if counts["stop"]:
        return {"refused": counts["stop"], "counts": counts}
    rot = Rotation(market, span)
    stressed = functools.partial(simulate_held, unit_of=listing_unit)

    def whole(report: dict[str, Any]) -> dict[str, Any]:
        years = {str(y): report["years_total_position_pct"].get(str(y), 0.0)
                 for y in range(span[0].year, span[1].year + 1)}
        return {**report, "years_total_position_pct": years, "stability": stability(years)}

    report = whole(measure(market, rotation_book(rot), span, simulate=stressed))
    bare = whole(measure(market, rotation_book(rot, hedge=None), span, simulate=stressed))
    dollar = whole(measure(market, rotation_book(rot, hedge="dollar"), span, simulate=stressed))
    engine = whole(measure(market, rotation_book(rot), span, simulate=simulate_held))
    nulls = [measure(market, rotation_book(rot, shift), span, simulate=stressed)["annual_sharpe"] for shift in rot.shifts()]
    rungs = {"2a_entry": report["clears_entry"], "2b_later_years": later_years(report["years_total_position_pct"]),
             "2c_beside_shifted_sides": beside_nulls(report["annual_sharpe"], nulls), "3_stability": report["stability"]}
    passes = bool(rungs["2a_entry"] and rungs["2b_later_years"]["passes"] and rungs["2c_beside_shifted_sides"]["passes"]
                  and rungs["3_stability"]["passes"])
    lead = not passes and bool(engine["clears_entry"]) and rungs["2c_beside_shifted_sides"]["passes"]
    years = report["years_total_position_pct"]
    total, best = sum(years.values()), max(years.values())
    side = ("annual_sharpe", "total_position_annual_pct", "years_total_position_pct")
    return {**report, "hypothesis": "H-D1", "logic": "L16", "counts": counts, "rungs": rungs, "passes": passes,
            "legs": deep_legs(report, bare),
            "legs_by_year_total_position_pct": {
                "alts": bare["years_total_position_pct"],
                "hedge": {y: round(years[y] - bare["years_total_position_pct"][y], 2) for y in years}},
            "largest_year_share": round(best / total, 3) if total > 0 and best > 0 else None,
            "dollar_hedged": {k: dollar[k] for k in side},
            "at_engine_cost": {k: engine[k] for k in (*side, "clears_entry", "cost_pct")},
            "reading": "passes" if passes else "cost_dependent_lead" if lead else "closed"}


# --- the ladder's bar (round 13, a tool round) --------------------------------------------------------------------

BAR_SHAPES = ("rank_week", "rank_fixed", "deep", "rotation", "crash")
BAR_BOOKS = 300                            # null books a shape is read on (the rotation shape has as many as it has shifts)
BAR_SEED = 3000                            # the rank shapes' random variables; the sweep's begin at 1000, round 9's at 2000
BAR_GRID = tuple(k * 2.5 for k in range(49))   # the net return a null book is moved to, % of total position a year: 0 .. 120
BAR_LEVELS = (0.5, 0.8)                    # the pass rates the bar is read at


def read_daily(daily: Mapping[date, Mapping[str, float]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """:func:`measure`'s reading of a daily series that is already simulated, with every year of the span present
    (a flat year is zero, as the hypothesis rounds count it). A test holds the two to the same numbers."""
    start, end = span
    sharpe, values = bs.annual_sharpe(daily, start, end)
    report: dict[str, Any] = {"annual_sharpe": sharpe, "sum_pct": round(sum(values) * 100, 2), "months": len(values)}
    report["total_position_annual_pct"] = bs.total_position_annual_pct(report["sum_pct"], report["months"])
    report["clears_entry"] = bs.clears_entry(report)
    by_year = dict.fromkeys(range(start.year, end.year + 1), 0.0)
    for day, row in daily.items():
        if day.year in by_year:
            by_year[day.year] += row["net"]
    report["years_total_position_pct"] = {str(y): round(v * 100 / bs.POSITION_TOTAL, 2) for y, v in by_year.items()}
    report["stability"] = stability(report["years_total_position_pct"])
    return report


def squeeze(daily: Mapping[date, Mapping[str, float]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """All of a daily series the ladder reads, and all a steady edge needs: net and the number of days with a row,
    by complete month and by year, and the cost. Three hundred full series do not fit beside the market; these do."""
    start, end = span
    months = bs._complete_months(start, end)
    net, held = dict.fromkeys(months, 0.0), dict.fromkeys(months, 0)
    year_net, year_held = dict.fromkeys(range(start.year, end.year + 1), 0.0), dict.fromkeys(range(start.year, end.year + 1), 0)
    cost = 0.0
    for day, row in daily.items():
        key = day.strftime("%Y-%m")
        if key in net:
            net[key] += row["net"]
            held[key] += 1
            cost += row.get("cost", 0.0)
        if day.year in year_net and start <= day <= end:
            year_net[day.year] += row["net"]
            year_held[day.year] += 1
    return {"net": [net[m] for m in months], "held": [held[m] for m in months],
            "year_net": year_net, "year_held": year_held, "cost": cost}


def read_squeezed(book: Mapping[str, Any], add: float = 0.0) -> dict[str, Any]:
    """:func:`read_daily` of the series ``book`` was squeezed from, with ``add`` put on every day it has a row. A book
    earns nothing while flat, so a year it is mostly out of gets less of what is added."""
    values = [n + add * h for n, h in zip(book["net"], book["held"])]
    spread = statistics.stdev(values) if len(values) > 1 else 0.0
    sharpe = round(statistics.fmean(values) / spread * math.sqrt(12), 3) if spread else None
    report: dict[str, Any] = {"annual_sharpe": sharpe, "sum_pct": round(sum(values) * 100, 2), "months": len(values)}
    report["total_position_annual_pct"] = bs.total_position_annual_pct(report["sum_pct"], report["months"])
    report["clears_entry"] = bs.clears_entry(report)
    report["years_total_position_pct"] = {str(y): round((book["year_net"][y] + add * book["year_held"][y]) * 100 / bs.POSITION_TOTAL, 2)
                                          for y in book["year_net"]}
    report["stability"] = stability(report["years_total_position_pct"])
    return report


def moved_to(book: Mapping[str, Any], net_pct: float) -> float | None:
    """What to add on each of the book's days so that its net return is ``net_pct`` of total position a year; None
    for a book that never holds anything."""
    days = sum(book["held"])
    if not days:
        return None
    return (net_pct / 100 * bs.POSITION_TOTAL * len(book["net"]) / 12 - sum(book["net"])) / days


def _crossing(rows: Sequence[Mapping[str, Any]], level: float) -> float | None:
    """The first net return on the grid at which the share passing every condition reaches ``level``; None when it
    is not reached. Not interpolated: the floor is a step, and a line across it would put the bar under the floor."""
    return next((row["net_pct"] for row in rows if row["all"] is not None and row["all"] >= level), None)


def bar_curve(books: Sequence[Mapping[str, Any]], grid: Sequence[float] = BAR_GRID) -> dict[str, Any]:
    """How large a steady net return a shape's null books need before they pass the ladder. Each null book is moved
    to the net return and read through rung 2's three conditions and rung 3; its null for 2(c) is the other books,
    unmoved. No real edge is this steady: what passes here is a floor under what a real book would need."""
    base = [read_squeezed(book) for book in books]
    sharpes = [b["annual_sharpe"] for b in base]
    years = len(books[0]["net"]) / 12 if books else 0
    rows = []
    for target in grid:
        seen = {"sharpe": 0, "floor": 0, "2a": 0, "2b": 0, "2c": 0, "3": 0, "all": 0}
        moved = 0
        for i, book in enumerate(books):
            add = moved_to(book, target)
            if add is None:
                continue
            moved += 1
            report = read_squeezed(book, add)
            sharpe, yearly = report["annual_sharpe"], report["total_position_annual_pct"]
            passed = {"sharpe": sharpe is not None and sharpe >= bs.ENTRY_SHARPE,
                      "floor": yearly is not None and yearly >= bs.ENTRY_RETURN_TOTAL_PCT,
                      "2a": report["clears_entry"],
                      "2b": later_years(report["years_total_position_pct"])["passes"],
                      "2c": beside_nulls(sharpe, sharpes[:i] + sharpes[i + 1:])["passes"],
                      "3": report["stability"]["passes"]}
            passed["all"] = passed["2a"] and passed["2b"] and passed["2c"] and passed["3"]
            for key, ok in passed.items():
                seen[key] += bool(ok)
        rows.append({"net_pct": target, **{k: round(v / moved, 3) if moved else None for k, v in seen.items()}})
    kept = [v for v in sharpes if v is not None]
    nets = [b["total_position_annual_pct"] for b in base if b["total_position_annual_pct"] is not None]
    costs = [book["cost"] * 100 / bs.POSITION_TOTAL / years for book in books] if years else []
    net, cost = (statistics.fmean(nets) if nets else None), (statistics.fmean(costs) if costs else None)
    return {"books": len(books),
            "null": {"net_total_position_annual_pct_mean": None if net is None else round(net, 2),
                     "cost_total_position_annual_pct_mean": None if cost is None else round(cost, 2),
                     "before_cost_total_position_annual_pct_mean": None if net is None or cost is None else round(net + cost, 2),
                     "annual_sharpe_mean": round(statistics.fmean(kept), 3) if kept else None,
                     "annual_sharpe_sd": round(statistics.stdev(kept), 3) if len(kept) > 1 else None},
            "floor_pct": bs.ENTRY_RETURN_TOTAL_PCT,
            "bar_net_pct": {str(level): _crossing(rows, level) for level in BAR_LEVELS},
            "curve": rows}


def bar_books(market: xsb.Market, shape: str, span: tuple[date, date] = SPAN, *, books: int = BAR_BOOKS,
              hourly: "Hourly | None" = None) -> list[dict[str, Any]]:
    """A shape's null books, each built the way the round that used the shape built its null and squeezed at once.

    ``rank_week`` / ``rank_fixed``: L1 on the top thirty with a random variable redrawn weekly / fixed per coin, the
    engine's cost (the ladder's own candidates). ``deep``: round 11's plain placebo. ``rotation``: round 12's shifted
    sides, every shift. ``crash``: round 10's placebo hours."""
    start, end = span
    stressed = functools.partial(simulate_held, unit_of=listing_unit)

    def held(simulate: Callable[..., Any], weigher: Callable[..., dict[str, float]], monthly: Mapping[date, Sequence[str]]) -> dict[str, Any]:
        return squeeze(simulate(market, bs.CADENCE, monthly, start=start, end=end, weigher=weigher)["daily"], span)

    if shape in ("rank_week", "rank_fixed"):
        monthly, kind = monthly_members(market, span), shape.split("_")[1]
        return [held(simulate_held, book(lab._control(kind, BAR_SEED + k), lambda _day: 1), monthly) for k in range(books)]
    if shape == "deep":
        monthly, pools = monthly_members(market, span), DeepFunding(market)
        return [held(stressed, deep_book(pools, placebo=f"bar:{k}"), monthly) for k in range(books)]
    if shape == "rotation":
        monthly, rot = monthly_members(market, span), Rotation(market, span)
        return [held(stressed, rotation_book(rot, shift), monthly) for shift in rot.shifts()]
    if shape == "crash":
        if hourly is None:
            raise ValueError("the crash shape needs the hourly opens")
        monthly, events = top_hundred(market, span), crash_events(hourly, span)
        return [squeeze(crash_daily(market, hourly, monthly, placebo_times(events, span, hourly, f"bar:{k}")), span)
                for k in range(books)]
    raise ValueError(f"unknown shape {shape!r}")


def _spread(values: Sequence[float | None]) -> dict[str, Any]:
    kept = sorted(v for v in values if v is not None)
    return {"count": len(kept), "mean": round(statistics.fmean(kept), 3) if kept else None,
            "max": kept[-1] if kept else None}


def run_l1(market: xsb.Market, candidate: Mapping[str, str], span: tuple[date, date] = SPAN,
           *, simulate: Callable[..., Any] | None = None) -> dict[str, Any]:
    """A one-direction book (L1 or L8) and the same book built on random variables."""
    simulate = simulate or ACCOUNTING[candidate.get("accounting", "engine")]
    build = BOOKS[candidate["logic"]]
    read = lab.variables()[candidate["variable"]][1]
    way = 1 if candidate["long"] == "high" else -1
    report = measure(market, build(read, lambda _day: way), span, simulate=simulate)
    names = list(lab.controls())
    picked = names[:RANDOM_BOOKS] + names[lab.CONTROLS_WEEKLY:lab.CONTROLS_WEEKLY + RANDOM_BOOKS]
    sharpes = {name: measure(market, build(lab.controls()[name][1], lambda _day: 1), span, simulate=simulate)["annual_sharpe"]
               for name in picked}
    report["random_books"] = {
        "redrawn_weekly": _spread([v for k, v in sharpes.items() if "week" in k]),
        "fixed_per_coin": _spread([v for k, v in sharpes.items() if "fixed" in k]),
        "at_or_above_this_book": sum(1 for v in sharpes.values() if v is not None and report["annual_sharpe"] is not None
                                     and v >= report["annual_sharpe"]),
    }
    return report


def run_l2(market: xsb.Market, candidate: Mapping[str, str], span: tuple[date, date] = SPAN,
           *, simulate: Callable[..., Any] | None = None) -> dict[str, Any]:
    simulate = simulate or ACCOUNTING[candidate.get("accounting", "engine")]
    read = lab.variables()[candidate["variable"]][1]
    monthly = monthly_members(market, span)
    days = sundays(span)
    axis = candidate["axis"]
    labels = {day: row.get(axis) for day, row in lab.scenario_labels(market, monthly, days, span).items()}
    ics = decision_ics(market, read, monthly, span)
    years = sorted({d.year for d in days})
    learned, signs_all = switching(ics, labels, years, held_out=False)
    held, signs_held = switching(ics, labels, years, held_out=True)
    in_sample = measure(market, book(read, learned), span, simulate=simulate)
    held_out = measure(market, book(read, held), span, simulate=simulate)
    placebo = []
    for k in range(PLACEBO_SCENARIOS):
        fake = dict(zip(days, shuffled_spells([labels[d] for d in days], f"{SPEC}|placebo|{axis}|{k}")))
        direction, _ = switching(ics, fake, years, held_out=True)
        placebo.append(measure(market, book(read, direction), span, simulate=simulate)["annual_sharpe"])
    return {"in_sample": in_sample, "held_out": held_out,
            "signs_in_sample": signs_all[str(years[0])], "signs_held_out": signs_held,
            "decisions_with_a_label": sum(1 for d in days if labels[d] is not None), "decisions": len(days),
            "placebo_scenarios": {**_spread(placebo),
                                  "at_or_above_held_out": sum(1 for v in placebo if v is not None
                                                              and held_out["annual_sharpe"] is not None
                                                              and v >= held_out["annual_sharpe"])}}


def latest_round() -> str:
    return max(candidate["round"] for candidate in CANDIDATES.values())


def run_round(market: xsb.Market, span: tuple[date, date] = SPAN, *, which: str | None = None) -> dict[str, Any]:
    """Every candidate of one round (the latest by default): a round is measured once, when it is registered."""
    which = which or latest_round()
    out = {}
    for name, candidate in CANDIDATES.items():
        if candidate["round"] != which:
            continue
        body = run_l2(market, candidate, span) if candidate["logic"] == "L2" else run_l1(market, candidate, span)
        out[name] = {"candidate": dict(candidate), **body}
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="strategy_ladder", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("list", "run", "confirm-counts", "confirm", "sweep", "transfer", "lead-check", "lead-legs",
                                            "listing-counts", "listing", "lower-counts", "lower",
                                            "crash-symbols", "crash-events", "crash-counts", "crash",
                                            "deep-counts", "deep", "rotation-counts", "rotation", "bar",
                                            "hot-counts", "hot", "gap-counts", "gap", "flush-counts", "flush",
                                            "basis-counts", "basis", "wide-counts", "wide", "mid-counts", "mid",
                                            "tier-gate", "tier-counts", "tier-sweep", "tier-lead", "door-size",
                                            "lower-gate", "lower-counts", "lower-map", "lower-sweep", "lower-overlap", "hourly-lead-overlap", "hp1",
                                            "cost-null", "cost-door", "cost-door-reading", "l6-null", "l6-reading",
                                            "lower-axes", "top-sens", "top-sens-reading", "null-legs-reading",
                                            "weekly-top", "weekly-top-family",
                                            "ha1-gate", "ha1-counts", "ha1", "sens", "axis-power",
                                            "lower-positioning-plan", "lower-positioning-digest",
                                            "lower-positioning-build", "lower-positioning-seal",
                                            "lower-spot-plan", "lower-spot-digest", "lower-spot-fetch", "lower-spot-seal",
                                            "lower-family", "top-account-build", "family", "leverage-doors", "r1-lower-overlap"))
    parser.add_argument("--family", choices=tuple(SENS_FAMILIES), default=None, help="sens: the sweep whose door is measured")
    parser.add_argument("--tier", choices=("top30", "rank31_100"), default=None, help="axis-power: the map tier read")
    parser.add_argument("--tiers", choices=("upper", "lower"), default=None,
                        help="leverage-doors: the two upper tiers or ranks 101+ (section 97)")
    parser.add_argument("--before", type=Path, default=None, help="lower-positioning-seal: the digest taken before the fetch")
    parser.add_argument("--null", type=Path, default=None, help="sens: that sweep's stored null books (JSON)")
    parser.add_argument("--tier-name", default=None, help="family: top30, rank31_100 or rank101_liquid")
    parser.add_argument("--reading", type=Path, default=None, help="family: the tier's recorded reading")
    parser.add_argument("--records", default=None, help="lower-family: the recorded sweep files, comma-separated, in order")
    parser.add_argument("--new", type=Path, default=None, help="lower-family: the new sweep file")
    parser.add_argument("--check", type=Path, default=None, help="lower-family: the recorded family reading the recorded books "
                        "must give; lower-axes: that group's recorded map on this tier")
    parser.add_argument("--seeds", default=None, help="top-sens: the seeds of this chunk, A:B")
    parser.add_argument("--legs", action="store_true",
                        help="sweep --only null: each book's price, funding and cost split (round 65; null books only)")
    parser.add_argument("--accounting", choices=("held4", "held"), default=SWEEP_ACCOUNTING,
                        help="sweep --only null, top-sens: how the top-30 book is held (round 64: held, weekly)")
    parser.add_argument("--shape", choices=BAR_SHAPES, default=None, help="bar: the book shape whose null books are read")
    parser.add_argument("--names", default=None,
                        help="sweep, tier-sweep, lower-sweep: only these books of the --only groups (comma list); "
                             "lower-axes: only these variables")
    parser.add_argument("--only", default=None,
                        help="sweep, transfer: variable groups (comma list), or `null` for the random books")
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    parser.add_argument("--round", default=None, help="default: the latest registered round")
    args = parser.parse_args(argv)
    if args.command == "list":
        print(json.dumps({"spec": SPEC, "span": [d.isoformat() for d in SPAN], "name_cap": NAME_CAP,
                          "candidates": CANDIDATES}, indent=1, ensure_ascii=False))
        return EXIT_OK
    host_cache = args.cache or Path(os.environ.get("RESEARCH_CACHE", str(Path.home() / "research" / "cache")))
    if args.command in HOST_COMMANDS:                     # host: file digests and values from zips, never a return
        if args.command == "lower-positioning-digest":
            print(json.dumps(shared_metrics_digest(host_cache), indent=1, sort_keys=True))
            return EXIT_OK
        if args.command == "lower-positioning-build":
            lower_metrics_build(host_cache)
            return EXIT_OK
        if args.command == "lower-spot-digest":
            print(json.dumps(shared_spot_digest(host_cache), indent=1, sort_keys=True))
            return EXIT_OK
        if args.command == "lower-spot-fetch":
            return lower_spot_fetch(host_cache)
        if args.command == "top-account-build":
            report = top_account_build(host_cache)
            print(json.dumps(report, indent=1, sort_keys=True))
            return EXIT_BLOCKED if report["moved"] else EXIT_OK
        if args.before is None:
            print(f"refused: {args.command} needs --before", file=sys.stderr)
            return EXIT_USAGE
        seal = lower_spot_seal if args.command == "lower-spot-seal" else lower_metrics_seal
        report = seal(host_cache, json.loads(args.before.read_text()))
        print(json.dumps(report, indent=1, sort_keys=True))
        return EXIT_BLOCKED if report["problems"] else EXIT_OK
    if not xsb._in_sandbox():
        print("refused: runs in the research sandbox only (scripts/research/sandbox_run.sh)", file=sys.stderr)
        return EXIT_USAGE
    cache = args.cache or Path(os.environ.get("RESEARCH_CACHE", str(Path.home() / "research" / "cache")))
    if args.command == "leverage-doors":
        if args.tiers is None:
            print("refused: leverage-doors needs --tiers upper|lower", file=sys.stderr)
            return EXIT_USAGE
        if args.check is None:
            print("refused: leverage-doors needs --check (hourly68b/doors.json for upper, pos45/counts.json for lower)",
                  file=sys.stderr)
            return EXIT_USAGE
        market = leverage_market(cache, args.tiers)
        if market is None:
            print("BLOCKED: contract types, the positioning values, the sealed ranks 101+ files or the hourly values "
                  "are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        reproduced = leverage_reproduce(market, args.tiers, json.loads(args.check.read_text(encoding="utf-8")))
        body = ({"reproduced": reproduced, **leverage_doors(market, args.tiers)} if reproduced["same"] else
                {"reproduced": reproduced, "refused": "the recorded reading did not come back: R1 is not read"})
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "command": args.command, "reads_returns": False, "judgement": None,
                          **body}, indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK if body["reproduced"]["same"] else EXIT_BLOCKED
    if args.command == "lower-positioning-plan":
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "tier": LOWER_NAME,
                          **lower_metrics_plan(market, cache / "archive-metrics")}, indent=1, sort_keys=True))
        return EXIT_OK
    if args.command == "lower-spot-plan":
        market = lab.hold(cache, attach=False)
        try:
            listing = set(json.loads((cache / lab.sp.SPOT_DIR / lab.ba.SYMBOLS_FILENAME).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            listing = set()
        if market is None or not listing:
            print("BLOCKED: contract types or the spot symbol list are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "tier": LOWER_NAME,
                          **lower_spot_plan(market, cache, listing)}, indent=1, sort_keys=True))
        return EXIT_OK
    if args.command == "family":
        if args.tier_name not in FAMILY_READERS or args.reading is None or args.new is None or args.null is None:
            print("refused: family needs --tier-name, --reading, --null and --new", file=sys.stderr)
            return EXIT_USAGE
        recorded = json.loads(args.reading.read_text(encoding="utf-8"))
        recorded = recorded.get("reading", recorded)
        stored = json.loads(args.null.read_text(encoding="utf-8"))
        null = stored["books"] if args.tier_name == "top30" else stored["null"]
        new = {n: b for n, b in json.loads(args.new.read_text(encoding="utf-8"))["books"].items()
               if not b.get("skipped") and b.get("annual_sharpe") is not None}
        body = tier_family(args.tier_name, recorded, null, new)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "tier": args.tier_name, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body["blocked"] else EXIT_OK
    if args.command == "lower-family":
        if not args.records or args.new is None or args.null is None:
            print("refused: lower-family needs --records, --new and --null", file=sys.stderr)
            return EXIT_USAGE
        recorded = [json.loads(Path(f).read_text(encoding="utf-8"))["books"] for f in args.records.split(",")]
        null = json.loads(args.null.read_text(encoding="utf-8"))["null"]
        try:
            family = lower_sweep_family(recorded, json.loads(args.new.read_text(encoding="utf-8"))["books"])
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return EXIT_USAGE
        before = lower_sweep_reading(lower_sweep_family(recorded, {}), null)
        if args.check is not None and json.loads(args.check.read_text(encoding="utf-8"))["reading"] != before:
            print("BLOCKED: the recorded books no longer give the recorded family reading", file=sys.stderr)
            return EXIT_BLOCKED
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "tier": LOWER_NAME,
                          "family": sorted(family), "recorded_reading": before,
                          "reading": lower_sweep_reading(family, null)}, indent=1, sort_keys=True))
        return EXIT_OK
    if args.command in ("confirm-counts", "confirm"):
        entry = next_confirm_read()
        if entry is None:
            print("refused: no registered confirm read is open (spent, or the budget is used)", file=sys.stderr)
            return EXIT_USAGE
        if entry["candidate"] not in CANDIDATES:
            print(f"refused: read {entry['read']} is registered for {entry['candidate']}, which is not a ladder "
                  "candidate: its own tool reads it", file=sys.stderr)
            return EXIT_USAGE
        bs.check_search_span(CONFIRM)
        # Only what the candidate reads is loaded: its variable's group says whether the attached series are needed.
        group = lab.variables()[CANDIDATES[entry["candidate"]]["variable"]][0]
        market = lab.hold(cache, (SPAN[0], CONFIRM[1]), attach=group in ATTACHED_GROUPS, flow=group == "trade_flow")
        if market is None:
            print("BLOCKED: contract types or the spot symbol list is missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = confirm_counts(market, entry) if args.command == "confirm-counts" else confirm(market, entry)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in CONFIRM], "command": args.command, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    bs.check_development_span(SPAN)
    if args.command in ("listing-counts", "listing"):
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = listing_counts(market) if args.command == "listing-counts" else listing_run(market)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "command": args.command, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command == "listing-counts" and body["stop"]) else EXIT_OK
    if args.command.startswith("crash"):
        archive = cache / "archive"
        if args.command == "crash-events":                       # the reference coin's bars alone decide the events
            body = crash_counts(None, load_hourly(archive, [HEDGE]))
        else:
            market = lab.hold(cache, attach=False)
            if market is None:
                print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
                return EXIT_BLOCKED
            names = sorted({HEDGE, *(s for members in top_hundred(market).values() for s in members)})
            if args.command == "crash-symbols":
                print(",".join(names))
                return EXIT_OK
            hourly = load_hourly(archive, names)
            body = crash_counts(market, hourly) if args.command == "crash-counts" else crash_run(market, hourly)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "command": args.command, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command != "crash" and body["stop"]) else EXIT_OK
    if args.command == "bar":
        if args.shape is None:
            print("usage: bar needs --shape", file=sys.stderr)
            return EXIT_USAGE
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        hourly = None
        if args.shape == "crash":
            names = sorted({HEDGE, *(s for members in top_hundred(market).values() for s in members)})
            hourly = load_hourly(cache / "archive", names)
        body = bar_curve(bar_books(market, args.shape, hourly=hourly))
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "command": args.command, "shape": args.shape, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    if args.command in ("rotation-counts", "rotation"):
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = rotation_counts(market) if args.command == "rotation-counts" else rotation_run(market)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "command": args.command, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command == "rotation-counts" and body["stop"]) else EXIT_OK
    if args.command in ("mid-counts", "mid"):
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = (mid_counts if args.command == "mid-counts" else mid_run)(market)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "command": args.command, **body}, indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command == "mid-counts" and body["stop"]) else EXIT_OK
    if args.command in ("ha1-gate", "ha1-counts", "ha1"):
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        if args.command == "ha1-gate":       # every=1 through the H-A1 path: round 40's sweep row for the variable
            body: dict[str, Any] = {"book": tier_sweep(market, {HA1_VARIABLE: lab.variables()[HA1_VARIABLE]},
                                                       tier=lower_sweep_tier(market))[HA1_VARIABLE]}
        elif args.command == "ha1-counts":
            body = ha1_counts(market)
        else:
            body = ha1_run(market)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "tier": LOWER_NAME, "variable": HA1_VARIABLE, "long": "high", "hold_weeks": HA1_EVERY,
                          "command": args.command, **body}, indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command == "ha1-counts" and body["stop"]) else EXIT_OK
    if args.command == "weekly-top-family":
        paths = [p for p in (args.records or "").split(",") if p]
        if not paths or args.null is None or args.reading is None:
            print("refused: weekly-top-family needs --records (the weekly-top runs), --null and --reading", file=sys.stderr)
            return EXIT_USAGE
        record = json.loads(args.reading.read_text(encoding="utf-8"))
        body = weekly_top_family([json.loads(Path(p).read_text(encoding="utf-8")) for p in paths],
                                 json.loads(args.null.read_text(encoding="utf-8")), record.get("reading", record))
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": args.command, "records": paths,
                          "logic": SWEEP_LOGIC, "accounting": WEEKLY_TOP_ACCOUNTING, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body["blocked"] else EXIT_OK
    if args.command == "null-legs-reading":
        paths = (args.records or "").split(",")
        if len(paths) != 4 or "" in paths:
            print("refused: null-legs-reading needs --records NEW_HELD4,NEW_HELD,RECORDED_HELD4,RECORDED_HELD",
                  file=sys.stderr)
            return EXIT_USAGE
        body = null_legs_reading(*(json.loads(Path(p).read_text(encoding="utf-8")) for p in paths))
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": args.command,
                          "records": paths, **body}, indent=1, sort_keys=True))
        return EXIT_OK if body["doors_pass"] else EXIT_BLOCKED
    if args.command == "top-sens-reading":
        if not args.records:
            print("refused: top-sens-reading needs --records, the chunk files", file=sys.stderr)
            return EXIT_USAGE
        try:
            alarms_range = (top_sens_false_alarm_range(json.loads(args.null.read_text(encoding="utf-8"))["books"])
                            if args.null is not None else TOP_SENS_FALSE_ALARM)
            body = top_sens_reading([json.loads(Path(f).read_text(encoding="utf-8")) for f in args.records.split(",")],
                                    alarms_range=alarms_range)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return EXIT_USAGE
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": args.command, **body},
                         indent=1, sort_keys=True))
        return EXIT_OK if body["doors_pass"] else EXIT_BLOCKED
    if args.command == "top-sens":
        if args.null is None or args.seeds is None:
            print("refused: top-sens needs --null (the top-30 sweep's null file) and --seeds A:B", file=sys.stderr)
            return EXIT_USAGE
        stored = json.loads(args.null.read_text(encoding="utf-8"))
        if (stored.get("logic") != SWEEP_LOGIC or len(stored.get("books", {})) != SWEEP_NULLS
                or stored.get("accounting") != args.accounting):
            print("refused: --null is not the top-30 sweep's 600 null books under --accounting", file=sys.stderr)
            return EXIT_USAGE
        try:
            first, last = (int(x) for x in args.seeds.split(":"))
            seeds = range(first, last)
            if seeds.start < 0 or seeds.stop > SENS_SEEDS or not seeds:
                raise ValueError
        except ValueError:
            print(f"refused: --seeds is A:B within 0:{SENS_SEEDS}", file=sys.stderr)
            return EXIT_USAGE
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        if lab.last_day(market) > SPAN[1]:
            print("refused: the market reaches past the search span", file=sys.stderr)
            return EXIT_USAGE
        body = top_sens_run(market, stored["books"], seeds, accounting=args.accounting)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "command": args.command, "logic": SWEEP_LOGIC, "planted": "reads the next week by construction",
                          "null_file_lake": stored.get("lake_snapshot"), **body}, indent=1, sort_keys=True))
        return EXIT_BLOCKED if body.get("refused") else EXIT_OK
    if args.command == "sens":
        if args.family is None or args.null is None:
            print("refused: sens needs --family and --null", file=sys.stderr)
            return EXIT_USAGE
        stored = json.loads(args.null.read_text(encoding="utf-8"))
        if stored.get("tier", SENS_FAMILIES[args.family]["tier"]) != SENS_FAMILIES[args.family]["tier"] or "null" not in stored:
            print("refused: --null is not that sweep's null file", file=sys.stderr)
            return EXIT_USAGE
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        if lab.last_day(market) > SPAN[1]:
            print("refused: the market reaches past the search span", file=sys.stderr)
            return EXIT_USAGE
        body = sens_run(market, args.family, stored["null"])
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "command": args.command, "null_file_lake": stored.get("lake_snapshot"), **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or body["false_alarm"]["stop"] or body["own_start_later"] else EXIT_OK
    if args.command == "l6-reading":
        if args.family is None or not args.records:
            print("refused: l6-reading needs --family and --records, the chunk files", file=sys.stderr)
            return EXIT_USAGE
        chunks = [json.loads(Path(f).read_text(encoding="utf-8")) for f in args.records.split(",")]
        if any(c.get("command") != "l6-null" or c.get("family") != args.family or c.get("refused") for c in chunks):
            print("refused: --records are not this family's l6-null chunks", file=sys.stderr)
            return EXIT_USAGE
        body = l6_reading([r for c in chunks for r in c["rows"]])
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": args.command, "family": args.family,
                          "lakes": sorted({c.get("lake_snapshot") for c in chunks}), **body}, indent=1, sort_keys=True))
        return EXIT_OK if body["doors_pass"] else EXIT_BLOCKED
    if args.command == "l6-null":
        try:
            lo, hi = (int(x) for x in (args.seeds or "").split(":"))
        except ValueError:
            print("refused: --seeds is A:B (the null keys of this chunk)", file=sys.stderr)
            return EXIT_USAGE
        if args.family is None or args.null is None:
            print("refused: l6-null needs --family and --null (that sweep's recorded null)", file=sys.stderr)
            return EXIT_USAGE
        if not 0 <= lo < hi <= SWEEP_NULLS:
            print(f"refused: --seeds must lie in 0:{SWEEP_NULLS}", file=sys.stderr)
            return EXIT_USAGE
        stored = json.loads(args.null.read_text(encoding="utf-8"))
        if "null" not in stored or stored.get("tier", SENS_FAMILIES[args.family]["tier"]) != SENS_FAMILIES[args.family]["tier"]:
            print("refused: --null is not that sweep's null file", file=sys.stderr)
            return EXIT_USAGE
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        tier = sens_tier(market, args.family)
        head = {"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC, "span": [d.isoformat() for d in SPAN],
                "last_day_read": lab.last_day(market).isoformat(), "command": args.command, "family": args.family,
                "null_file_lake": stored.get("lake_snapshot")}
        refused = l6_hedge_door(market)
        differ = None if refused else sens_null_check(tier, stored["null"])
        if refused or differ:
            print(json.dumps({**head, "refused": refused or f"the recorded null books differ when recomputed: {differ}"},
                             indent=1, sort_keys=True))
            return EXIT_BLOCKED
        print(json.dumps({**head, "keys": [lo, hi],
                          "rows": l6_chunk(tier, range(lo, hi), SENS_FAMILIES[args.family]["start"])}, indent=1, sort_keys=True))
        return EXIT_OK
    if args.command == "cost-door-reading":
        if not args.records:
            print("refused: cost-door-reading needs --records, the chunk files", file=sys.stderr)
            return EXIT_USAGE
        chunks = [json.loads(Path(f).read_text(encoding="utf-8")) for f in args.records.split(",")]
        seeds = sorted({s for c in chunks for s in c.get("seeds", [])})
        body = cost_door_reading([r for c in chunks for r in c["rows"]], len(seeds))
        if seeds != list(range(len(seeds))):
            body = {"doors": {"seeds": "the chunks do not hold seeds 0 .. n-1 once each"}, "doors_pass": False}
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": args.command, "seeds": len(seeds),
                          **body}, indent=1, sort_keys=True))
        return EXIT_OK if body["doors_pass"] else EXIT_BLOCKED
    if args.command in ("cost-null", "cost-door"):
        try:
            lo, hi = (int(x) for x in (args.seeds or "").split(":"))
        except ValueError:
            print("refused: --seeds is A:B", file=sys.stderr)
            return EXIT_USAGE
        if args.null is None or (args.command == "cost-door" and not args.records):
            print("refused: needs --null (the recorded ranks 31-100 null) and, for cost-door, --records (the L25 null files)",
                  file=sys.stderr)
            return EXIT_USAGE
        null22 = json.loads(args.null.read_text(encoding="utf-8"))
        null22 = null22.get("null", null22)
        limit = SWEEP_NULLS if args.command == "cost-null" else SENS_SEEDS
        if not 0 <= lo < hi <= limit:
            print(f"refused: --seeds must lie in 0:{limit}", file=sys.stderr)
            return EXIT_USAGE
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        tier = TierSweep(market)
        head = {"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC, "span": [d.isoformat() for d in SPAN],
                "last_day_read": lab.last_day(market).isoformat(), "command": args.command, "blend": L25_BLEND}
        differ = sens_null_check(tier, null22)
        if differ:
            print(json.dumps({**head, "refused": f"the recorded null books differ when recomputed: {differ}"}, indent=1, sort_keys=True))
            return EXIT_BLOCKED
        start = SENS_FAMILIES["mid"]["start"]
        if args.command == "cost-null":
            print(json.dumps({**head, "keys": [lo, hi], "null": cost_door_null(tier, range(lo, hi), start)}, indent=1, sort_keys=True))
            return EXIT_OK
        null25: dict[str, Any] = {}
        for f in args.records.split(","):
            null25.update(json.loads(Path(f).read_text(encoding="utf-8"))["null"])
        if sorted(null25) != sorted(f"tier:{k}" for k in range(SWEEP_NULLS)):
            print("refused: the L25 null files do not hold the 600 null books once each", file=sys.stderr)
            return EXIT_USAGE
        months = len(tier.months(start))
        nulls = {"L22": _null_sharpes(null22, start.isoformat(), months), "L25": _null_sharpes(null25, start.isoformat(), months)}
        print(json.dumps({**head, "seeds": list(range(lo, hi)), "null_books": {k: len(v) for k, v in nulls.items()},
                          "rows": cost_door_chunk(tier, nulls, range(lo, hi), start)}, indent=1, sort_keys=True))
        return EXIT_OK
    if args.command == "hp1":
        if args.check is None or args.null is None:
            print("refused: hp1 needs --check (round 69's top-30 sweep file) and --null (round 64's weekly null)", file=sys.stderr)
            return EXIT_USAGE
        null = json.loads(args.null.read_text(encoding="utf-8"))
        if null.get("accounting") != HP1["accounting"] or null.get("logic") != SWEEP_LOGIC or len(null.get("books", {})) != SWEEP_NULLS:
            print("refused: --null is not round 64's 600 weekly null books", file=sys.stderr)
            return EXIT_USAGE
        recorded = json.loads(args.check.read_text(encoding="utf-8")).get("books", {}).get(HP1["variable"])
        if not recorded:
            print("refused: --check holds no recorded row of the variable", file=sys.stderr)
            return EXIT_USAGE
        market = lab.hold_hourly(cache)
        if market is None:
            print("BLOCKED: contract types or the hourly values are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        head = {"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC, "span": [d.isoformat() for d in SPAN],
                "last_day_read": lab.last_day(market).isoformat(), "command": args.command}
        differ = hp1_gate(market, recorded)
        if differ:
            print(json.dumps({**head, "refused": "the recorded four-week row does not build again", "differ": differ},
                             indent=1, sort_keys=True))
            return EXIT_BLOCKED
        counts = hp1_counts(market)
        if counts["stop"]:
            print(json.dumps({**head, "gate": "passed", "counts": counts}, indent=1, sort_keys=True))
            return EXIT_BLOCKED
        print(json.dumps({**head, "gate": "passed", "counts": counts, **hp1(market, null["books"])},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    if args.command == "hourly-lead-overlap":
        market = lab.hold(cache, attach=False, flow=True)
        if market is not None:
            lab.attach_hourly(market, cache / "archive")
        if market is None or not market.hourly_values:
            print("BLOCKED: contract types or the hourly values are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "command": args.command, **hourly_lead_overlap(market)},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    if args.command == "r1-lower-overlap":
        if args.check is None:
            print("refused: r1-lower-overlap needs --check (lower41/overlap.json, round 41's recorded overlap)", file=sys.stderr)
            return EXIT_USAGE
        market = lower_positioning_market(cache)
        if market is None:
            print("BLOCKED: contract types or the sealed ranks 101+ positioning files are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        market = lab.attach_trade_flow(market, cache / "archive", SPAN)
        recorded = json.loads(args.check.read_text(encoding="utf-8"))
        again = lower_lead_overlap(market)
        same = bool(recorded.get("leads")) and again["leads"] == recorded.get("leads") and again["compared"] == recorded.get("compared")
        body = ({"reproduced": True, **r1_lower_overlap(market)} if same else
                {"reproduced": False, "refused": "round 41's overlap did not come back: R1 is not read"})
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "tier": LOWER_NAME, "command": args.command, "judgement": None, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK if same else EXIT_BLOCKED
    if args.command == "lower-overlap":
        market = lab.hold(cache, attach=False, flow=True)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "tier": LOWER_NAME, "command": args.command, **lower_lead_overlap(market)},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    if args.command in ("lower-gate", "lower-counts", "lower-map", "lower-sweep", "lower-axes"):
        wanted = set((args.only or "").split(",")) - {""}
        recorded_map: dict[str, Any] = {}
        if args.command == "lower-axes":
            if args.check is None:
                print("refused: lower-axes needs --check, the group's recorded map on this tier", file=sys.stderr)
                return EXIT_USAGE
            recorded_map = json.loads(args.check.read_text(encoding="utf-8"))
            if recorded_map.get("command") != "lower-map" or recorded_map.get("only") != sorted(wanted):
                print("refused: --check is not this group's lower-map file", file=sys.stderr)
                return EXIT_USAGE
        refused = wanted & lower_refused_groups()
        names = {n: v for n, v in lower_names().items() if v[0] in wanted}
        if refused:
            print(f"refused: every variable of {sorted(refused)} is struck on this tier", file=sys.stderr)
            return EXIT_USAGE
        if args.command != "lower-gate" and not names and not (args.command == "lower-sweep" and wanted == {"null"}):
            print("refused: --only names no group with a variable read on this tier (or `null` for lower-sweep)", file=sys.stderr)
            return EXIT_USAGE
        if args.command in ("lower-map", "lower-axes"):    # a group's struck variables are read too; no lead is taken from them
            names = {n: v for n, v in lab.variables().items() if v[0] in wanted}
        if args.command in ("lower-sweep", "lower-axes") and args.names is not None:
            try:
                names = pick_names(names, args.names)
            except ValueError as exc:
                print(f"refused: {exc}", file=sys.stderr)
                return EXIT_USAGE
        try:
            if "positioning" in wanted:                   # this tier's own files only (section 63), read alone
                if wanted != {"positioning"}:
                    raise ValueError("positioning is read alone on this tier")
                market = lower_positioning_market(cache)
                if market is None:
                    print("BLOCKED: this tier's positioning fetch is not sealed (section 63)", file=sys.stderr)
                    return EXIT_BLOCKED
            elif "spot_flow" in wanted:                   # the spot pairs' flow on round 46's sealed roots (section 67)
                if wanted != {"spot_flow"}:
                    raise ValueError("spot_flow is read alone on this tier")
                market = lower_spot_flow_market(cache)
                if market is None:
                    print("BLOCKED: this tier's spot fetch is not sealed (section 64)", file=sys.stderr)
                    return EXIT_BLOCKED
            elif "spot" in wanted:                        # this tier's own fetch beside the shared root (section 64)
                if wanted != {"spot"}:
                    raise ValueError("spot is read alone on this tier")
                market = lower_spot_market(cache)
                if market is None:
                    print("BLOCKED: this tier's spot fetch is not sealed (section 64)", file=sys.stderr)
                    return EXIT_BLOCKED
            else:
                market = lab.hold(cache, attach=False) if args.command == "lower-gate" else sweep_market(cache, wanted)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if market is None:
            print("BLOCKED: contract types, the spot symbol list or the attached values are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        if args.command == "lower-gate":
            body: dict[str, Any] = {"book": lower_gate(market), "variable": LOWER_GATE_RECORD, "long": "low"}
            if "spot" in wanted:
                body["spot_agree"] = lower_spot_agree(cache)
            if wanted & {"positioning", "spot"}:
                if "positioning" in wanted:
                    body["metrics_agree"] = lower_metrics_agree(cache, market)
                if args.null is not None:
                    stored = json.loads(args.null.read_text(encoding="utf-8"))
                    body["null_check"] = sens_null_check(lower_sweep_tier(market), stored["null"]) or "matches"
        elif args.command == "lower-counts":
            body = lower_tier_counts(market, names)
        elif args.command == "lower-map":
            body = lower_map(market, names)
        elif args.command == "lower-axes":
            body = lower_axes(market, names, recorded_map)
        elif wanted == {"null"}:
            body = {"null": tier_sweep_null(market, tier=lower_sweep_tier(market))}
        else:
            body = {"books": lower_sweep(market, names)}
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "tier": LOWER_NAME, "logic": MID_NAMES[1], "left_out": lower_out(), "coverage_floor": LOWER_COVERAGE,
                          "only": sorted(wanted), "command": args.command, **body}, indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if args.command == "lower-axes" and body.get("refused") else EXIT_OK
    if args.command == "axis-power":
        if args.tier is None:
            print("refused: axis-power needs --tier", file=sys.stderr)
            return EXIT_USAGE
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        if lab.last_day(market) > SPAN[1]:
            print("refused: the market reaches past the search span", file=sys.stderr)
            return EXIT_USAGE
        lines = lab.chance(lab.grid(market, lab.controls())["cells"])
        recomputed = {h: round(lines[h]["largest_abs_t"], 2) for h in AXIS_POWER_LINE_RECORD}
        if recomputed != AXIS_POWER_LINE_RECORD:
            body: dict[str, Any] = {"refused": f"the map's line is {recomputed}, not the record's {AXIS_POWER_LINE_RECORD}"}
        else:
            body = axis_power(market, args.tier, lines)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "command": args.command, "planted": "built from the forward return the cell reads: a calibration, "
                          "not a variable", "line_recomputed": recomputed, **body}, indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or body["reading"]["stop"] else EXIT_OK
    if args.command == "door-size":
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        lines = lab.chance(lab.grid(market, lab.controls())["cells"])
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "command": args.command, "planted": "built from the forward return the cell reads: a calibration, "
                          "not a variable", **door_size(market, lines)}, indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    if args.command == "tier-lead":
        if args.only not in TIER_LEADS:
            print(f"refused: --only names a lead of the tier sweep: {sorted(TIER_LEADS)}", file=sys.stderr)
            return EXIT_USAGE
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "command": args.command, **tier_lead_check(market, args.only)},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    if args.command in ("tier-gate", "tier-counts", "tier-sweep"):
        wanted = set((args.only or "").split(",")) - {""}
        names = {n: v for n, v in tier_sweep_names().items() if v[0] in wanted}
        if args.command != "tier-gate" and not names and wanted != {"null"}:
            print("refused: --only names no group with a book on this tier (or `null`)", file=sys.stderr)
            return EXIT_USAGE
        if args.command == "tier-sweep" and args.names is not None:
            try:
                names = pick_names(names, args.names)
            except ValueError as exc:
                print(f"refused: {exc}", file=sys.stderr)
                return EXIT_USAGE
        if args.command == "tier-counts" and wanted == {"null"}:
            print("refused: the counts are per variable group", file=sys.stderr)
            return EXIT_USAGE
        try:
            market = lab.hold(cache, attach=False) if args.command == "tier-gate" else sweep_market(cache, wanted)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if market is None:
            print("BLOCKED: contract types, the spot symbol list or the attached values are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        if args.command == "tier-gate":
            body: dict[str, Any] = {"book": tier_sweep_gate(market), "variable": MID_VARIABLE, "long": "low"}
        elif args.command == "tier-counts":
            body = tier_sweep_counts(market, names)
        elif wanted == {"null"}:
            body = {"null": tier_sweep_null(market)}
        else:
            body = {"books": tier_sweep(market, names)}
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "tier": TIER_SWEEP_TIER, "logic": MID_NAMES[1], "left_out": TIER_SWEEP_OUT,
                          "only": sorted(wanted), "command": args.command, **body}, indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    if args.command in ("wide-counts", "wide"):
        market = lab.hold(cache, WIDE_SPAN, attach=False)
        if market is not None:
            market = with_positioning(cache, market, WIDE_SPAN)
        if market is None:
            print("BLOCKED: contract types or the derived positioning values are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = (wide_counts if args.command == "wide-counts" else wide_run)(market)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in WIDE_SPAN], "command": args.command, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command == "wide-counts" and body["stop"]) else EXIT_OK
    if args.command in ("flush-counts", "flush"):
        market = lab.hold(cache, FLUSH_SPAN, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        members = {s for names in monthly_members(market, FLUSH_SPAN).values() for s in names}
        market.closing_oi = closing_oi(cache / "archive-metrics" / "metrics", members)
        crashes = crash_days_of(load_hourly(cache / "archive", [HEDGE]))
        body = (flush_counts if args.command == "flush-counts" else flush_run)(market, crash_days=crashes)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in FLUSH_SPAN], "command": args.command, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command == "flush-counts" and body["stop"]) else EXIT_OK
    if args.command in ("hot-counts", "hot", "gap-counts", "gap", "basis-counts", "basis"):
        market = lab.hold(cache, attach=False)
        if market is not None and args.command.startswith(("gap", "basis")):
            market = with_spot(cache, market)
        if market is None:
            print("BLOCKED: contract types or the spot listing are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = {"hot-counts": hot_counts, "hot": hot_run, "gap-counts": gap_counts, "gap": gap_run,
                "basis-counts": basis_counts, "basis": basis_run}[args.command](market)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "command": args.command, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command.endswith("counts") and body["stop"]) else EXIT_OK
    if args.command in ("deep-counts", "deep"):
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = deep_counts(market) if args.command == "deep-counts" else deep_run(market)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "command": args.command, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command == "deep-counts" and body["stop"]) else EXIT_OK
    if args.command in ("lower-counts", "lower"):
        market = lab.hold(cache, attach=False)
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = lower_counts(market) if args.command == "lower-counts" else lower_run(market)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "command": args.command, **body},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") or (args.command == "lower-counts" and body["stop"]) else EXIT_OK
    if args.command in ("lead-check", "lead-legs"):
        if args.only not in LEADS:
            print(f"refused: --only names a lead: {sorted(LEADS)}", file=sys.stderr)
            return EXIT_USAGE
        market = sweep_market(cache, {LEADS[args.only]["group"]})
        if market is None:
            print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "command": args.command, "judgement": None,
                          **(lead_check if args.command == "lead-check" else lead_attribution)(market, args.only)},
                         indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    if args.command == "weekly-top":
        wanted = set((args.only or "").split(",")) - {""}
        if args.reading is None or not wanted:
            print("refused: weekly-top needs --only (groups) and --reading (the recorded top-30 family)", file=sys.stderr)
            return EXIT_USAGE
        record = json.loads(args.reading.read_text(encoding="utf-8"))
        record = record.get("reading", record)
        try:
            names = weekly_top_names(record, wanted)
            if len(wanted) == 1 and next(iter(wanted)) in WEEKLY_TOP_LOADERS:
                market = getattr(lab, WEEKLY_TOP_LOADERS[next(iter(wanted))])(cache)
            else:
                market = sweep_market(cache, wanted)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if market is None:
            print("BLOCKED: a piece the load needs is missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = weekly_top_sweep(market, names, record)
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "logic": SWEEP_LOGIC, "accounting": WEEKLY_TOP_ACCOUNTING, "only": sorted(wanted),
                          "command": args.command, **body}, indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_BLOCKED if body.get("refused") else EXIT_OK
    if args.command in ("sweep", "transfer"):
        wanted = set((args.only or "").split(",")) - {""}
        names = null_variables() if wanted == {"null"} else {n: v for n, v in lab.variables().items() if v[0] in wanted}
        if not names:
            print("refused: --only names no registered variable group (or `null`)", file=sys.stderr)
            return EXIT_USAGE
        if args.accounting != SWEEP_ACCOUNTING and (args.command != "sweep" or wanted != {"null"}):
            print("refused: another accounting builds the null books only (round 64)", file=sys.stderr)
            return EXIT_USAGE
        if args.legs and (args.command != "sweep" or wanted != {"null"}):
            print("refused: --legs splits the null books only (round 65); no real variable is read", file=sys.stderr)
            return EXIT_USAGE
        if args.command == "sweep" and args.names is not None:
            try:
                names = pick_names(names, args.names)
            except ValueError as exc:
                print(f"refused: {exc}", file=sys.stderr)
                return EXIT_USAGE
        try:
            market = sweep_market(cache, wanted)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if market is None:
            print("BLOCKED: contract types, the spot symbol list or the attached values are missing from the cache", file=sys.stderr)
            return EXIT_BLOCKED
        body = ({"books": sweep(market, names, accounting=args.accounting, legs=args.legs)} if args.command == "sweep" else
                {"splits": [[[d.isoformat() for d in span] for span in pair] for pair in TRANSFER_SPLITS],
                 "books": transfer(market, names)})
        print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                          "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                          "logic": SWEEP_LOGIC, "accounting": args.accounting, "only": sorted(wanted), "command": args.command,
                          **body}, indent=1, sort_keys=True, ensure_ascii=False))
        return EXIT_OK
    groups = {lab.variables()[c["variable"]][0] for c in CANDIDATES.values() if c["round"] == (args.round or latest_round())}
    market = lab.hold(cache, attach=bool(groups & ATTACHED_GROUPS), flow="trade_flow" in groups)
    if market is None:
        print("BLOCKED: contract types or the spot symbol list is missing from the cache", file=sys.stderr)
        return EXIT_BLOCKED
    print(json.dumps({"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                      "span": [d.isoformat() for d in SPAN], "last_day_read": lab.last_day(market).isoformat(),
                      "net_of_costs": True, "judgement": None, "entry_rule": {
                          "annual_sharpe": bs.ENTRY_SHARPE, "total_position_annual_pct": bs.ENTRY_RETURN_TOTAL_PCT},
                      "round": args.round or latest_round(),
                      "candidates": run_round(market, which=args.round)}, indent=1, sort_keys=True, ensure_ascii=False))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
