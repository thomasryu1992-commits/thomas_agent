"""The registered variables' map on the month's top ten: one cell a variable, read once.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` sections 255 (the draft Thomas answered) and 256 (this
registration). Thomas's word lifts one clause for this one reading: a variable the top-thirty sweep did not carry is
"not measured again under another control". Nothing else is lifted, and a lead here is a line on the map: it opens
no book, no scenario book and no pair.

- **The cell:** over the month's ten members, the rank correlation of a variable with the return of the next seven
  days at each weekly decision, its mean and t over the whole search span. No scenario, no 28-day cell, and no
  tercile spread: at ten names that spread is a one-variable book's return before cost.
- **The names:** :data:`READ`, twenty-eight of the registry's sixty-four. The other thirty-six are written out by
  the clause that keeps each out (:data:`OUT`); no cell of theirs is built. A shape reads its base inside itself
  (the funding's change reads the 30-day funding); what is not built is the base's own cell.
- **The line is the record's, by its own code:** ``signal_lab.candidates`` over the 124 random variables'
  ``signal_lab.chance``, with no cap: |t| above the largest any random variable reached, and week-to-week rank
  persistence of at least ``signal_lab.MIN_PERSISTENCE``.
- **The doors, in order:** the span, the universe, coverage (a filter, the frame's line and count), the controls.
  A stopping door that is not passed means :func:`real_cells` is never called.
- **Never:** another variable, cell, line, control or span after the reading; a book from a lead.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.mvp_runtime import timeutil  # noqa: E402
from runtime.mvp_runtime.cli_common import EXIT_BLOCKED, EXIT_OK, EXIT_USAGE  # noqa: E402
from scripts.research import cross_section_basket as xsb  # noqa: E402
from scripts.research import signal_lab as lab  # noqa: E402
from scripts.research import top10_door as td  # noqa: E402
from scripts.research import top10_pair as tp  # noqa: E402

SPEC = "TOP10_MAP_V0.1"
SPAN = lab.SPAN
HORIZON = 7                                # days held: the one horizon read
TIER = "top10"
SCENARIO = "all"                           # the one cell: every decision of the span
COVER_SHARE = tp.COVER_SHARE               # the frame's line (section 226.2 (5)), the object the pair doors read
Names = Mapping[str, tuple[str, lab.Variable]]

# The thirty-six names no cell is built for, by the clause that keeps each out (section 255.3).
OUT: Mapping[str, tuple[str, ...]] = {
    "section 153: the past of a re-ranking inside the top ten is not measured (momentum, M04's legs)":
        ("momentum_7", "momentum_30", "momentum_90", "momentum_change_30", "momentum_position_30",
         "residual_momentum_30", "oi_growth_30", "ls_level_30"),
    "frame (5), by the files' dates: positioning from 2022, depth from 2023":
        ("top_level_30", "divergence_30", "taker_level_30", "ls_change_30", "top_change_30", "taker_change_30",
         "ls_position_30", "top_position_30", "taker_position_30", "imbalance_1_30", "imbalance_5_30", "depth_growth_30"),
    "struck on every tier: no book is built from them":
        ("vol_30", "idio_vol_30", "max_30", "skew_30", "range_30", "beta_30", "extreme_days_30", "spread_change_30",
         "trade_size_position_30"),
    "the legs of the two closed pairs (sections 249.6, 252.4)":
        ("volume_growth_30", "trade_size_growth_30", "spot_taker_share_30", "taker_buy_share_30"),
    "section 53.6: the funding lead, never on another tier or window": ("funding_30", "funding_7"),
    "section 59.8: H-A1, never on another tier": ("listing_age",),
}
STRUCK_GROUP = "struck on every tier: no book is built from them"
READ: tuple[str, ...] = (
    "illiquidity_30", "spread_30", "spread_position_30", "spread_7", "spread_14", "spread_90",
    "funding_change_30", "funding_position_30",
    "spot_share_30", "spot_share_change_30", "spot_share_position_30",
    "trade_size_30", "taker_buy_share_change_30", "taker_buy_share_position_30",
    "premium_30", "premium_change_30", "premium_position_30", "premium_7", "premium_14", "premium_90",
    "spot_trade_size_30", "spot_taker_share_change_30", "spot_taker_share_position_30",
    "spot_taker_share_7", "spot_taker_share_14", "spot_taker_share_90",
    "price_delay_30", "volume_peak_share_30",
)


# --- the names ------------------------------------------------------------------------------------------------------

def read_names() -> Names:
    """The twenty-eight registered readings, in :data:`READ`'s order. Stops when the registry is no longer the
    sixty-four names the registration split, or the list struck on every tier is no longer the nine it wrote out."""
    registry = lab.variables()
    out = [name for names in OUT.values() for name in names]
    if len(set(out)) != len(out) or len(set(READ)) != len(READ) or set(out) & set(READ):
        raise ValueError("a name is written twice in the registered split")
    if set(out) | set(READ) != set(registry):
        moved = sorted(set(registry) ^ (set(out) | set(READ)))
        raise ValueError(f"the registry is not the one the registration split: {', '.join(moved)}")
    struck = {name for (tier, name) in lab.SPREAD_NO_BOOK if tier == "*"}
    if struck != set(OUT[STRUCK_GROUP]):
        raise ValueError("the list struck on every tier is not the nine the registration wrote out")
    return {name: registry[name] for name in READ}


# --- the cell -------------------------------------------------------------------------------------------------------

def cells(market: xsb.Market, names: Names, monthly: Mapping[date, Sequence[str]],
          span: tuple[date, date] = SPAN) -> dict[str, dict[str, Any]]:
    """One cell a name: the 7-day, all-weeks cell ``signal_lab.grid`` builds for a tier whose members are the
    month's ten, with its ranked-names count and week-to-week rank persistence, and nothing else: no other
    horizon, no scenario, no tercile spread."""
    samples: dict[str, list[tuple[int, float, float]]] = {name: [] for name in names}
    ranked: dict[str, list[int]] = {name: [] for name in names}
    steady: dict[str, list[float]] = {name: [] for name in names}
    previous: dict[str, dict[str, float]] = {}
    for position, day in enumerate(lab.decisions(span, HORIZON)):
        returns = {}
        for symbol in monthly.get(date(day.year, day.month, 1), ()):
            value = lab.forward_return(market, symbol, day, HORIZON)
            if value is not None:
                returns[symbol] = value
        for name, (_group, read) in names.items():
            values = {s: v for s in returns if (v := read(market, s, day)) is not None}
            ranked[name].append(len(values))
            before = previous.get(name)
            if before:
                shared = [(before[s], values[s]) for s in values if s in before]
                if len(shared) >= lab.MIN_NAMES and (rho := lab.rank_correlation(shared)) is not None:
                    steady[name].append(rho)
            previous[name] = values
            if len(values) < lab.MIN_NAMES:
                continue
            ic = lab.rank_correlation([(values[s], returns[s]) for s in values])
            if ic is not None:
                samples[name].append((position, ic, 0.0))
    out = {}
    for name, (group, _read) in names.items():
        body = lab.cell(samples[name], scenario=SCENARIO)
        body.pop("tercile_spread_bps", None)
        body.pop("spread_t", None)
        counts = ranked[name]
        out[name] = {"variable": name, "group": group, "tier": TIER, "horizon_days": HORIZON, "scenario": SCENARIO, **body,
                     "mean_names_ranked": round(statistics.fmean(counts), 1) if counts else None,
                     "share_of_decisions_ranked": (round(sum(1 for c in counts if c >= lab.MIN_NAMES) / len(counts), 3)
                                                   if counts else None),
                     "rank_persistence": round(statistics.fmean(steady[name]), 3) if steady[name] else None}
    return out


def real_cells(market: xsb.Market, names: Names, monthly: Mapping[date, Sequence[str]],
               span: tuple[date, date] = SPAN) -> dict[str, dict[str, Any]]:
    """The registered variables' cells: the one place a real variable's rank correlation is built. The run calls it
    once, after every stopping door, with the names the coverage door kept."""
    return cells(market, names, monthly, span)


# --- the doors ------------------------------------------------------------------------------------------------------

def coverage(market: xsb.Market, names: Names, monthly: Mapping[date, Sequence[str]],
             span: tuple[date, date] = SPAN) -> dict[str, dict[str, Any]]:
    """Door 2, inputs only: each name by the frame's own count (``top10_pair.coverage``: of a year's member-days
    with a bar, those with a value) and line (``top10_pair.covers``: every span year, at least
    :data:`COVER_SHARE`, on the counts as counted — a year that fills exactly the line passes)."""
    return {name: tp.coverage(market, monthly, [read], span) for name, (_group, read) in names.items()}


def without_values(market: xsb.Market, names: Names, monthly: Mapping[date, Sequence[str]],
                   span: tuple[date, date] = SPAN) -> list[str]:
    """The names with no value at any member-decision of the span: a series that was not loaded would otherwise
    read as a variable the coverage door filtered."""
    days = tp.decisions(monthly, span)
    return [name for name, (_group, read) in names.items()
            if not any(read(market, symbol, day) is not None for day, members in days for symbol in members)]


def control_facts(control_cells: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """What the random variables produced, for the result's scoring: per kind the spread of the mean rank
    correlation and the largest |t|, and the one variable that set the line."""
    shown = [c for c in control_cells.values() if not c["too_few"] and c.get("t") is not None]
    kinds: dict[str, Any] = {}
    for kind in ("week", "fixed"):
        rows = [c for c in shown if c["variable"].startswith(f"control_{kind}_")]
        means = [c["mean_rank_correlation"] for c in rows]
        kinds[kind] = {"cells": len(rows),
                       "sd_of_mean_rank_correlation": round(statistics.stdev(means), 4) if len(means) > 1 else None,
                       "largest_abs_mean_rank_correlation": max((abs(m) for m in means), default=None),
                       "largest_abs_t": max((abs(c["t"]) for c in rows), default=None)}
    top = max(shown, key=lambda c: (abs(c["t"]), c["variable"]), default=None)
    setter = None if top is None else {k: top[k] for k in ("variable", "t", "mean_rank_correlation", "decisions")}
    return {"cells": len(control_cells), "shown": len(shown), "kinds": kinds, "line_set_by": setter}


# --- the run --------------------------------------------------------------------------------------------------------

def run(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN, *,
        names: Names | None = None, controls: Names | None = None) -> dict[str, Any]:
    """The registered order: coverage (a filter), the controls, then the kept variables and the record's lead rule.
    ``names`` and ``controls`` default to the registered twenty-eight and the record's 124."""
    names = read_names() if names is None else names
    controls = lab.controls() if controls is None else controls
    covered = coverage(market, names, monthly, span)
    kept = {name: names[name] for name in names if covered[name]["passes"]}
    body: dict[str, Any] = {"doors": {"coverage": {"line": COVER_SHARE, "variables": covered,
                                                   "kept": list(kept), "filtered": [n for n in names if n not in kept]}},
                            "registered": {"read": list(names), "controls": len(controls), "horizon_days": HORIZON,
                                           "scenario": SCENARIO, "tier": TIER}}
    if not kept:
        return {**body, "outcome": "STOPPED", "stopped_at": "coverage", "reads_real_variables": False}
    control_cells = cells(market, controls, monthly, span)
    facts = control_facts(control_cells)
    body["controls"] = facts
    if facts["shown"] != len(controls):
        return {**body, "outcome": "STOPPED", "stopped_at": "controls", "reads_real_variables": False}
    against = lab.chance(list(control_cells.values()))
    real = real_cells(market, kept, monthly, span)
    rows = list(real.values())
    summary = {f"{name}|{TIER}": {"rank_persistence": c["rank_persistence"]} for name, c in real.items()}
    leads = lab.candidates({"cells": rows, "variables": summary}, against, cap=None)
    return {**body, "line": against[str(HORIZON)], "cells": rows, "leads": leads,
            "outcome": "LEADS" if leads["met_the_rule"] else "NO_LEAD", "stopped_at": None, "reads_real_variables": True}


# --- the market -----------------------------------------------------------------------------------------------------

def attach(market: xsb.Market, cache: Path, held: Sequence[str], span: tuple[date, date] = SPAN) -> xsb.Market:
    """Hang the premium index of the coins the universe ever holds (``signal_lab.read_premium``, the map's own
    reader, cut at the span's end) and the hourly values (``signal_lab.attach_hourly`` as it is: the top ten lie
    inside the tiers it builds for)."""
    market.premium = lab.read_premium(cache, sorted(set(held)), span[1])
    return lab.attach_hourly(market, cache / "archive", span)


def last_day(market: xsb.Market) -> date | None:
    """The last day anything attached reaches: ``signal_lab.last_day``, and the spot pairs' flow, the premium
    and the hourly values, which it does not look at."""
    days = [d for d in (lab.last_day(market),) if d is not None]
    for attached in ("spot_flow", "premium", "hourly_values"):
        days += [max(v) for v in (getattr(market, attached, None) or {}).values() if v]
    return max(days) if days else None


def inputs(market: xsb.Market, monthly: Mapping[date, Sequence[str]], held: Sequence[str]) -> dict[str, Any]:
    """Counts of what was attached, no value among them."""
    return {"months_with_ten": sum(1 for members in monthly.values() if members), "coins_ever_held": len(held),
            "held_with_premium": sum(1 for s in held if (getattr(market, "premium", None) or {}).get(s)),
            "held_with_hourly": sum(1 for s in held if (getattr(market, "hourly_values", None) or {}).get(s)),
            "held_with_spot_pair": sum(1 for s in held if (getattr(market, "spot_of", None) or {}).get(s)),
            "weekly_decisions": len(lab.decisions(SPAN, HORIZON))}


# --- the command ----------------------------------------------------------------------------------------------------

def _emit(body: Mapping[str, Any], market: xsb.Market) -> None:
    latest = last_day(market)
    head = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": "map",
            "span": [d.isoformat() for d in SPAN], **xsb.provenance(),
            "last_day_read": latest.isoformat() if latest else None}
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_map", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("map",))
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    parser.add_argument("--members", type=Path, default=None, help="the recorded members-top10.json")
    args = parser.parse_args(argv)
    if args.members is None:
        print("refused: map needs --members", file=sys.stderr)
        return EXIT_USAGE
    try:
        recorded = json.loads(args.members.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"refused: cannot read --members: {error}", file=sys.stderr)
        return EXIT_USAGE
    if not xsb._in_sandbox():
        print("refused: runs in the research sandbox only (scripts/research/sandbox_run.sh)", file=sys.stderr)
        return EXIT_USAGE
    names = read_names()
    cache = args.cache or Path(os.environ.get("RESEARCH_CACHE", str(Path.home() / "research" / "cache")))
    market = lab.hold_spot_flow(cache, SPAN)
    if market is None:
        print("BLOCKED: the contract types or the spot listing are missing from the cache", file=sys.stderr)
        return EXIT_BLOCKED
    monthly = td.monthly_top10(market)
    held = sorted({symbol for members in monthly.values() for symbol in members})
    market = attach(market, cache, held)
    counted = {"inputs": inputs(market, monthly, held)}
    latest = last_day(market)
    if latest is None or latest > SPAN[1]:
        _emit({**counted, "outcome": "STOPPED", "stopped_at": "span", "reads_real_variables": False}, market)
        return EXIT_BLOCKED
    differ = td.members_differ(monthly, recorded.get("top10") or {})
    if differ:
        _emit({**counted, "outcome": "STOPPED", "stopped_at": "universe", "months_that_differ": len(differ),
               "reads_real_variables": False}, market)
        return EXIT_BLOCKED
    empty = without_values(market, names, monthly)
    if empty:
        print(f"BLOCKED: no value anywhere in the span for {', '.join(empty)}; nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    body = run(market, monthly)
    _emit({**counted, **body}, market)
    return EXIT_OK if body["reads_real_variables"] else EXIT_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
