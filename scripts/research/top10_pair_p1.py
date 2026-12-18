"""P1 on the top-10 book: the three doors that read no return.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` section 251, on the frame of section 226 and the name written in
section 228.7. Nothing here computes a return of any book: the command builds weekly weights and counts, and stops.
P2's module (``top10_pair``) and its constants are not touched; the helpers taken from it are the ones that are
given their readings, score and side.

- **The score:** over the names the book can rank that week, the rank of the spot pair's 30-day taker-buy share
  plus the reversed rank of the perp's 30-day taker-buy share. The book buys the high side (:data:`LONG_HIGH`).
- **The lines are the frame's, the same objects P2's doors read:** the book stands in each registered year, both
  legs have a value for :data:`COVER_SHARE` of every span year's member-days, and no listed book's weekly weights
  are the score's again (:data:`OVERLAP_MAX`, over at least :data:`MIN_COMPARED` decisions).
- **The list:** the nine variables struck on every tier, the two legs, the books the form's line 5 names (the spot
  taker share's two shapes, the spot share, the taker level, M04's two legs) and M04's own score, the sum of its
  two legs' ranks, on this score's names (:data:`COMPOSITES`).
- **A member without a spot pair is an unfilled cell,** a result of the coverage door. A leg or a listed variable
  with no value anywhere in the span is a series that was not loaded: the command stops with nothing printed.
- **The market:** the perp bars with their trade flow, the spot bars and the spot pairs' flow
  (``signal_lab.hold_spot_flow``), then the positioning values of the coins the universe ever holds, cut at the
  span's end (:func:`attach_positioning`). Weights on the search span only.
- **Never:** a return; another form, window, leg, side or list after a count; P2's list or lines moved.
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
from scripts.research import metrics_basket_search as ms  # noqa: E402
from scripts.research import signal_lab as lab  # noqa: E402
from scripts.research import strategy_ladder as sl  # noqa: E402
from scripts.research import top10_door as td  # noqa: E402
from scripts.research import top10_pair as tp  # noqa: E402

SPEC = "TOP10_PAIR_P1_V0.1"
SPAN = sl.SPAN
Legs = Sequence[tuple[str, int]]
LEGS: Legs = (("spot_taker_share_30", 1), ("taker_buy_share_30", -1))   # (registered variable, 1: its rank, -1: reversed)
LONG_HIGH = True                           # the high side of the score is bought
COVER_SHARE = tp.COVER_SHARE               # the frame's lines, the objects P2's doors read (section 226.2 (4), (5))
OVERLAP_MAX = tp.OVERLAP_MAX
MIN_COMPARED = tp.MIN_COMPARED
STRUCK = tp.STRUCK
# The legs, then the form's line 5: the spot taker share's shapes (sections 67 - 69), S01's variable, F02's, M04's two.
NEAREST = ("spot_taker_share_30", "taker_buy_share_30", "spot_taker_share_change_30", "spot_taker_share_position_30",
           "spot_share_30", "taker_level_30", "oi_growth_30", "ls_level_30")
COMPOSITES: Mapping[str, Legs] = {"m04_rank_sum": (("oi_growth_30", 1), ("ls_level_30", 1))}   # M04's score, by rank


# --- the score and the list -----------------------------------------------------------------------------------------

def listed(nearest: Sequence[str] = NEAREST) -> tuple[str, ...]:
    """The single-variable books the score is laid beside: every variable struck on all tiers, by code, then
    ``nearest``. Stops when the struck list is no longer the registered nine."""
    struck = tuple(sorted(name for (tier, name) in lab.SPREAD_NO_BOOK if tier == "*"))
    if len(struck) != STRUCK:
        raise ValueError(f"the list struck on every tier holds {len(struck)} variables, not the registered {STRUCK}")
    return struck + tuple(name for name in nearest if name not in struck)


def rank_sum_of(legs: Legs, *, last: bool = False) -> tp.Scorer:
    """The sum of each leg's rank over the given names, a reversed leg as (names + 1) less its rank. ``last`` reads
    the legs from the end of each row: a composite laid beside the score, whose own readings come first."""
    def score(rows: Mapping[str, Sequence[float]]) -> dict[str, float]:
        out = dict.fromkeys(rows, 0.0)
        for index, (_name, way) in enumerate(legs):
            at = index - len(legs) if last else index
            ranks = tp.ascending_ranks({s: row[at] for s, row in rows.items()})
            for s, rank in ranks.items():
                out[s] += rank if way > 0 else len(rows) + 1 - rank
        return out
    return score


rank_sum = rank_sum_of(LEGS)


def others_of(names: Sequence[str], composites: Mapping[str, Legs]) -> dict[str, tuple[list[lab.Variable], tp.Scorer]]:
    """Each listed book as (its readings, its score): a variable is its own value, a composite its legs' rank sum."""
    registry = lab.variables()
    out: dict[str, tuple[list[lab.Variable], tp.Scorer]] = {name: ([registry[name][1]], tp.last_value) for name in names}
    for name, legs in composites.items():
        if name in out:
            raise ValueError(f"{name} is listed twice")
        out[name] = ([registry[leg][1] for leg, _way in legs], rank_sum_of(legs, last=True))
    return out


# --- the doors ------------------------------------------------------------------------------------------------------

def standing(market: xsb.Market, monthly: Mapping[date, Sequence[str]], reads: Sequence[lab.Variable], score: tp.Scorer,
             long_high: bool, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """How often the book on the score stands, by year, with the count of ranked names in the weeks it does."""
    years: dict[int, dict[str, Any]] = {}
    for day, members in tp.decisions(monthly, span):
        row = years.setdefault(day.year, {"decisions": 0, "stood": 0, "names": {}})
        row["decisions"] += 1
        _, parts = tp.week(market, members, day, reads, score, long_high=long_high, offset=True)
        if parts:
            row["stood"] += 1
            row["names"][str(parts["names"])] = row["names"].get(str(parts["names"]), 0) + 1
    for row in years.values():
        row["share"] = round(row["stood"] / row["decisions"], 4)
    return {"years": {str(y): years[y] for y in sorted(years)}, "passes": tp.stands(years)}


def overlap(market: xsb.Market, monthly: Mapping[date, Sequence[str]], reads: Sequence[lab.Variable], score: tp.Scorer,
            long_high: bool, others: Mapping[str, tuple[Sequence[lab.Variable], tp.Scorer]],
            span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The cosine of the score's weekly weights and each other book's, both without the offset, at every decision
    where both stand. Another book ranks the score's own names less those without its readings and buys its high
    side. The door reads the size of each median."""
    alike: dict[str, list[float]] = {name: [] for name in others}
    legs: list[float] = []
    stood = 0
    for day, members in tp.decisions(monthly, span):
        own, _ = tp.week(market, members, day, reads, score, long_high=long_high, offset=False)
        if not own:
            continue
        stood += 1
        if len(reads) == 2:
            rows, _, _ = tp.rankable(market, members, day, reads)
            pair = lab.rank_correlation([(row[0], row[1]) for row in rows.values()])   # the two legs as read
            if pair is not None:
                legs.append(pair)
        for name, (extra, other_score) in others.items():
            other, _ = tp.week(market, members, day, [*reads, *extra], other_score, long_high=True, offset=False)
            if other and (value := tp._cosine(own, other)) is not None:
                alike[name].append(value)
    table = {name: {"decisions": len(v), "median": round(statistics.median(v), 4) if v else None,
                    "share_at_or_over": round(sum(1 for x in v if abs(x) >= OVERLAP_MAX) / len(v), 4) if v else None}
             for name, v in alike.items()}
    return {"decisions_with_a_book": stood, "beside": table, "threshold": OVERLAP_MAX, "min_compared": MIN_COMPARED,
            "leg_rank_correlation_median": round(statistics.median(legs), 4) if legs else None,
            "same_book_as": tp.same_books(table), "not_compared": tp.thin(table), "passes": tp.apart(table)}


def doors_of(market: xsb.Market, monthly: Mapping[date, Sequence[str]], legs: Legs, long_high: bool,
             names: Sequence[str], composites: Mapping[str, Legs], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Three doors for a score of two ranked legs, in the frame's order. All three are counted (inputs only); the
    outcome names the first that is not passed."""
    registry = lab.variables()
    reads = [registry[name][1] for name, _way in legs]
    score = rank_sum_of(legs)
    body = {"standing": standing(market, monthly, reads, score, long_high, span),
            "coverage": tp.coverage(market, monthly, reads, span),
            "overlap": overlap(market, monthly, reads, score, long_high, others_of(names, composites), span)}
    closed = next((door for door in ("standing", "coverage", "overlap") if not body[door]["passes"]), None)
    return {**body, "outcome": "PASS" if closed is None else "CLOSED", "closed_at": closed, "reads_returns": False,
            "score": {"legs": [list(leg) for leg in legs], "long_high": long_high, "beside": list(names),
                      "composites": {name: [list(leg) for leg in parts] for name, parts in composites.items()}}}


def doors(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The registered run: P1's three doors."""
    return doors_of(market, monthly, LEGS, LONG_HIGH, listed(), COMPOSITES, span)


def without_values(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> list[str]:
    """The legs and listed variables with no value at any member-decision of the span: a series that was not loaded
    would otherwise read as a door that closed."""
    registry = lab.variables()
    days = tp.decisions(monthly, span)
    names = dict.fromkeys([name for name, _way in LEGS] + list(listed())
                          + [leg for legs in COMPOSITES.values() for leg, _way in legs])
    return [name for name in names
            if not any(registry[name][1](market, symbol, day) is not None for day, members in days for symbol in members)]


# --- the market -----------------------------------------------------------------------------------------------------

def attach_positioning(market: xsb.Market, cache: Path, symbols: Sequence[str], end: date) -> xsb.Market:
    """Hang the derived positioning values of ``symbols`` alone, cut at ``end``: what ``signal_lab.hold_positioning``
    attaches for every coin on disk, read one file a coin so the whole set is never in memory."""
    daily: dict[str, dict[date, dict[str, Any]]] = {}
    for symbol in sorted(set(symbols)):
        path = ms.derived_path(cache, symbol)
        if not path.exists():
            continue
        days = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                day = date.fromisoformat(row[0])
                if day <= end:
                    days[day] = dict(zip(ms.COLUMNS, row[1:]))
        daily[symbol] = days
    market.metrics = daily
    return market


def last_day(market: xsb.Market) -> date | None:
    """The last day anything attached reaches: ``signal_lab.last_day`` and the spot pairs' flow, which it does not
    look at."""
    days = [d for d in (lab.last_day(market),) if d is not None]
    days += [max(v) for v in (getattr(market, "spot_flow", None) or {}).values() if v]
    return max(days) if days else None


# --- the command ----------------------------------------------------------------------------------------------------

def _emit(body: Mapping[str, Any], market: xsb.Market) -> None:
    head = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": "doors",
            "span": [d.isoformat() for d in SPAN], "reads": "inputs only: weights and counts, no return",
            **xsb.provenance(), "last_day_read": last_day(market).isoformat()}
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_pair_p1", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("doors",))
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    parser.add_argument("--members", type=Path, default=None, help="the recorded members-top10.json")
    args = parser.parse_args(argv)
    if args.members is None:
        print("refused: doors needs --members", file=sys.stderr)
        return EXIT_USAGE
    try:
        recorded = json.loads(args.members.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"refused: cannot read --members: {error}", file=sys.stderr)
        return EXIT_USAGE
    if not xsb._in_sandbox():
        print("refused: runs in the research sandbox only (scripts/research/sandbox_run.sh)", file=sys.stderr)
        return EXIT_USAGE
    cache = args.cache or Path(os.environ.get("RESEARCH_CACHE", str(Path.home() / "research" / "cache")))
    market = lab.hold_spot_flow(cache, SPAN)
    if market is None:
        print("BLOCKED: the contract types or the spot listing are missing from the cache", file=sys.stderr)
        return EXIT_BLOCKED
    monthly = td.monthly_top10(market)
    held = sorted({symbol for members in monthly.values() for symbol in members})
    market = attach_positioning(market, cache, held, SPAN[1])
    if last_day(market) > SPAN[1]:
        print("refused: the market reaches past the search span", file=sys.stderr)
        return EXIT_USAGE
    differ = td.members_differ(monthly, recorded.get("top10") or {})
    if differ:
        print(f"BLOCKED: the universe is not the recorded one in {len(differ)} month(s); nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    empty = without_values(market, monthly)
    if empty:
        print(f"BLOCKED: no value anywhere in the span for {', '.join(empty)}; nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    body = doors(market, monthly)
    _emit(body, market)
    return EXIT_OK if body["outcome"] == "PASS" else EXIT_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
