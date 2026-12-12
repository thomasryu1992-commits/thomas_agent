"""The entrant book on the top ten: its three doors, inputs only.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` sections 301 (the design, on paper) and 302 (the registration).
Thomas put the entrant row on the bench with lines 1 - 3 of the hypothesis form unfilled (2026-12-09). This module
builds the book's weekly weights and counts, and stops: no return of any book is computed here.

- **The book:** in a month whose month before also has ten names, the month's entrants (names not among the month
  before's ten) against the month's stayers. Each side is weighed by one over volatility with the book's name cap
  (``top10_book.inverse_volatility_shares``: a side of one or two names gets equal shares), and Bitcoin carries the
  beta offset. The same two sides are held at every weekly decision of the month (section 301.3).
- **The names:** the month's ten after tail-out (``strategy_ladder.without_tail``) with a 30-day volatility and a beta
  (``top10_pair.rankable`` with no reading). A week stands with :data:`top10_book.MIN_NAMES` such names and at least
  one on each side; otherwise it is flat.
- **The side does not enter the doors.** The book here holds the entrants long. Standing and coverage do not see the
  sign and the overlap door reads the size of the cosine, so the registered two-sided return step (section 301.5) is
  not chosen here and nothing here can choose it.
- **Three doors** (section 301.4): the book stands at :data:`top10_book.STAND_SHARE` of each year's weekly decisions
  (the rank book's line carried to an event book: Claude's choice); the volatility and the beta are both there for
  :data:`top10_pair.COVER_SHARE` of every year's member-days; the size of the median cosine beside each book in
  :func:`beside` stays under :data:`top10_pair.OVERLAP_MAX`.
- **A run that could not read its inputs is not a result:** a listed variable, the volatility or the beta with no value
  anywhere in the span stops the command with nothing printed.
- **Never:** a return; another form, holding, list of books or line after the count; a second run.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.mvp_runtime import timeutil  # noqa: E402
from runtime.mvp_runtime.cli_common import EXIT_BLOCKED, EXIT_OK, EXIT_USAGE  # noqa: E402
from scripts.research import basket_search as bs  # noqa: E402
from scripts.research import cross_section_basket as xsb  # noqa: E402
from scripts.research import signal_lab as lab  # noqa: E402
from scripts.research import strategy_ladder as sl  # noqa: E402
from scripts.research import top10_book as tb  # noqa: E402
from scripts.research import top10_door as td  # noqa: E402
from scripts.research import top10_pair as tp  # noqa: E402

SPEC = "TOP10_ENTRANT_DOORS_V0.1"
SPAN = sl.SPAN
STRUCK = tp.STRUCK                          # the variables no book is built from on any tier (section 226.2 (4))
NEAREST = ("volume_growth_30", "trade_size_growth_30")   # A03's variable and P2's other leg (section 301.4)
DOORS = ("standing", "coverage", "overlap")


def beside() -> tuple[str, ...]:
    """The books the entrant book is laid beside: every variable struck on all tiers, by code, then :data:`NEAREST`."""
    struck = tuple(sorted(name for (tier, name) in lab.SPREAD_NO_BOOK if tier == "*"))
    if len(struck) != STRUCK:
        raise ValueError(f"the list struck on every tier holds {len(struck)} variables, not the registered {STRUCK}")
    return struck + tuple(name for name in NEAREST if name not in struck)


def month_entrants(monthly: Mapping[date, Sequence[str]]) -> dict[date, frozenset[str]]:
    """Each month with ten names whose month before has ten: the names not among the month before's. A month after
    a month without ten has no entry (who is new cannot be said) and the book is flat in it."""
    out: dict[date, frozenset[str]] = {}
    for month in sorted(monthly):
        before = monthly.get((month - timedelta(days=1)).replace(day=1)) or ()
        now = monthly.get(month) or ()
        if now and before:
            out[month] = frozenset(s for s in now if s not in set(before))
    return out


def _vol(market: xsb.Market, symbol: str, day: date) -> float | None:
    value = bs.FEATURES["vol"](market, symbol, day, lab.LOOKBACK)
    return value if value else None


def _beta(market: xsb.Market, symbol: str, day: date) -> float | None:
    return 1.0 if symbol == sl.HEDGE else bs.FEATURES["beta"](market, symbol, day, lab.LOOKBACK)


WEIGHING = (_vol, _beta)                    # what the coverage door asks of every member-day (section 301.4)


def week(market: xsb.Market, members: Sequence[str], day: date, entrants: frozenset[str] | None,
         *, offset: bool) -> tuple[dict[str, float], dict[str, Any]]:
    """The book's weights at ``day``: the entrants long, the stayers short, one a side. ``offset=False`` gives the two
    sides before the Bitcoin offset (the weights the overlap door compares). Flat (empty) when the month has no
    entry, under :data:`top10_book.MIN_NAMES` names, or with a side empty."""
    if entrants is None:
        return {}, {}
    rows, vols, betas = tp.rankable(market, members, day, [])
    new = sorted(s for s in rows if s in entrants)
    old = sorted(s for s in rows if s not in entrants)
    if len(rows) < tb.MIN_NAMES or not new or not old:
        return {}, {}
    weights = dict(tb.inverse_volatility_shares({s: vols[s] for s in new}))
    weights.update({s: -w for s, w in tb.inverse_volatility_shares({s: vols[s] for s in old}).items()})
    parts: dict[str, Any] = {"names": len(rows), "entrants": len(new), "stayers": len(old)}
    if offset:
        exposure = sum(w * betas[s] for s, w in weights.items())
        weights[sl.HEDGE] = weights.get(sl.HEDGE, 0.0) - exposure
        parts["hedge"] = abs(exposure)
    return weights, parts


def _month(day: date) -> date:
    return date(day.year, day.month, 1)


def standing(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """How often the book stands, by year, with the count of entrants in the weeks it does."""
    entry = month_entrants(monthly)
    years: dict[int, dict[str, Any]] = {}
    for day, members in tp.decisions(monthly, span):
        row = years.setdefault(day.year, {"decisions": 0, "stood": 0, "entrants": {}})
        row["decisions"] += 1
        _, parts = week(market, members, day, entry.get(_month(day)), offset=True)
        if parts:
            row["stood"] += 1
            row["entrants"][str(parts["entrants"])] = row["entrants"].get(str(parts["entrants"]), 0) + 1
    for row in years.values():
        row["share"] = round(row["stood"] / row["decisions"], 4)
    return {"years": {str(y): years[y] for y in sorted(years)}, "passes": tp.stands(years)}


def coverage(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Of the member-days of each year, the share with both the volatility and the beta (``top10_pair.coverage``)."""
    return tp.coverage(market, monthly, list(WEIGHING), span)


def overlap(market: xsb.Market, monthly: Mapping[date, Sequence[str]], others: Mapping[str, lab.Variable],
            span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The cosine of the book's weekly weights and each other book's, both without the offset, at every decision
    where both stand; the other book ranks the book's own names less those without its value. The door reads the
    size of each median."""
    entry = month_entrants(monthly)
    alike: dict[str, list[float]] = {name: [] for name in others}
    stood = 0
    for day, members in tp.decisions(monthly, span):
        own, _ = week(market, members, day, entry.get(_month(day)), offset=False)
        if not own:
            continue
        stood += 1
        for name, read in others.items():
            other = tp.laid_beside(market, members, day, [], read)
            if other and (value := tp._cosine(own, other)) is not None:
                alike[name].append(value)
    table = {name: {"decisions": len(v), "median": round(statistics.median(v), 4) if v else None,
                    "share_at_or_over": round(sum(1 for x in v if abs(x) >= tp.OVERLAP_MAX) / len(v), 4) if v else None}
             for name, v in alike.items()}
    return {"decisions_with_a_book": stood, "beside": table, "threshold": tp.OVERLAP_MAX, "min_compared": tp.MIN_COMPARED,
            "same_book_as": tp.same_books(table), "not_compared": tp.thin(table), "passes": tp.apart(table)}


def doors(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The registered run: the three doors in the frame's order. All three are counted (they read inputs only); the
    outcome names the first that is not passed."""
    registry = lab.variables()
    body = {"standing": standing(market, monthly, span), "coverage": coverage(market, monthly, span),
            "overlap": overlap(market, monthly, {name: registry[name][1] for name in beside()}, span)}
    closed = next((door for door in DOORS if not body[door]["passes"]), None)
    return {**body, "outcome": "PASS" if closed is None else "CLOSED", "closed_at": closed, "reads_returns": False,
            "book": {"long": "entrants", "short": "stayers", "holding": "every weekly decision of the month",
                     "beside": list(beside())}}


def without_values(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> list[str]:
    """The listed variables, the volatility or the beta with no value at any member-decision of the span."""
    registry = lab.variables()
    days = tp.decisions(monthly, span)
    reads = {**{name: registry[name][1] for name in beside()}, "vol": _vol, "beta": _beta}
    return [name for name, read in reads.items()
            if not any(read(market, symbol, day) is not None for day, members in days for symbol in members)]


def _emit(body: Mapping[str, Any], market: xsb.Market) -> None:
    head = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": "doors",
            "span": [d.isoformat() for d in SPAN],
            "reads": "inputs only: weekly weights and counts of the entrant book, no return",
            **xsb.provenance(), "last_day_read": lab.last_day(market).isoformat()}
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_entrant_doors", description=__doc__.splitlines()[0])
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
    market = lab.hold(cache, attach=False, flow=True)              # P2's doors' load: the same books were read on it
    if market is None:
        print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
        return EXIT_BLOCKED
    monthly = td.monthly_top10(market)
    if lab.last_day(market) > SPAN[1]:
        print("refused: the market reaches past the search span", file=sys.stderr)
        return EXIT_USAGE
    differ = td.members_differ(monthly, recorded.get("top10") or {})
    if differ:
        print(f"BLOCKED: the universe is not the recorded one in {len(differ)} month(s); nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    missing = without_values(market, monthly)
    if missing:
        print(f"BLOCKED: no value anywhere in the span for {', '.join(missing)}; nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    _emit(doors(market, monthly), market)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
