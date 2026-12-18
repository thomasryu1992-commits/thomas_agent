"""Coins newly among the top ten: where do they sit on 30-day volume growth among the ten? Inputs only.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` section 272. Section 213.3 closed the row "entrants against the
names that stayed" on a reading that was never counted: an entrant is a coin whose trading volume grew a lot, so the
row is A03's reading at another threshold. This count asks that one fact. Nothing here computes a return or a weight.

- **Entrant:** a name among a month's ten that was not among the month before's ten. Both months must have ten.
- **The day:** the book's first weekly decision of the entry month (``top10_pair.decisions``), the first day a book
  on the ten could act on the new list.
- **The seat:** the members' :data:`VARIABLE` on that day, ordered as the book orders a ranking variable (the value,
  then the name). An entrant is on the high side when its position is above the middle rank: the side a book that
  buys the high end holds (``top10_book.book_weights``). Under :data:`MIN_NAMES` names with a value nobody is seated.
- **The number:** over the entry months of :data:`YEARS`, the share of the seated entrants on the high side.
- **The line:** :data:`LINE`, halfway between a seat by chance and every entrant on the high side.
- **Not counted:** a year in which fewer than :data:`COVER_SHARE` of the entrants are seated makes the whole count
  "not counted", never "under the line".
- **Never:** a return, a weight, a book; another day, window, variable, line or split after the count.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.mvp_runtime import timeutil  # noqa: E402
from runtime.mvp_runtime.cli_common import EXIT_BLOCKED, EXIT_OK, EXIT_USAGE  # noqa: E402
from scripts.research import cross_section_basket as xsb  # noqa: E402
from scripts.research import signal_lab as lab  # noqa: E402
from scripts.research import strategy_ladder as sl  # noqa: E402
from scripts.research import top10_book as tb  # noqa: E402
from scripts.research import top10_door as td  # noqa: E402
from scripts.research import top10_pair as tp  # noqa: E402
from scripts.research import top10_pair_p1 as p1  # noqa: E402

SPEC = "TOP10_ENTRANTS_V0.1"
SPAN = sl.SPAN
VARIABLE = "volume_growth_30"              # A03's variable: the reading section 213.3 tied the row to
YEARS = (2021, 2022, 2023, 2024)           # the entry years section 213.3 counted from the members list
RECORDED = {2021: 28, 2022: 46, 2023: 40, 2024: 34}     # that count; printed beside ours, it gates nothing
LINE = 0.75                                # halfway between a seat by chance (one half) and all on the high side
COVER_SHARE = tp.COVER_SHARE               # the frame's coverage line (section 226.2)
MIN_NAMES = tb.MIN_NAMES                   # under this many ranked names the book is flat (section 220)


def entries(monthly: Mapping[date, Sequence[str]]) -> list[tuple[date, tuple[str, ...]]]:
    """Each entry month of :data:`YEARS` with its entrants, in the list's order. A month without ten names, or after
    a month without ten, has no entry: who is new cannot be said."""
    out = []
    for month in sorted(monthly):
        before = monthly.get((month - timedelta(days=1)).replace(day=1)) or ()
        now = monthly.get(month) or ()
        if month.year in YEARS and now and before:
            out.append((month, tuple(s for s in now if s not in set(before))))
    return out


def first_decisions(monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> dict[date, date]:
    """The book's first weekly decision of each month that has ten members."""
    out: dict[date, date] = {}
    for day, _ in tp.decisions(monthly, span):
        out.setdefault(date(day.year, day.month, 1), day)
    return out


def seat(values: Mapping[str, float], symbol: str) -> tuple[int, int] | None:
    """The name's position from the low end and the count of ranked names, in the book's order; None when the name
    has no value or fewer than :data:`MIN_NAMES` names have one."""
    if symbol not in values or len(values) < MIN_NAMES:
        return None
    order = sorted(values, key=lambda s: (values[s], s))
    return order.index(symbol) + 1, len(order)


def high_side(position: int, names: int) -> bool:
    """Above the middle rank: the side the book holds long when it buys the high end."""
    return position > (names + 1) / 2


def read_table(years: Mapping[int, Mapping[str, int]], from_top: Mapping[int, int]) -> dict[str, Any]:
    """The count's table and its reading. ``high_end`` is None when the count is not counted."""
    rows: dict[str, Any] = {}
    for year in YEARS:
        row = years[year]
        cover = row["seated"] / row["entrants"] if row["entrants"] else None
        rows[str(year)] = {**row, "seated_share": round(cover, 4) if cover is not None else None,
                           "covered": cover is not None and cover >= COVER_SHARE,
                           "high_side_share": round(row["high_side"] / row["seated"], 4) if row["seated"] else None}
    seated = sum(years[year]["seated"] for year in YEARS)
    high = sum(years[year]["high_side"] for year in YEARS)
    counted = all(row["covered"] for row in rows.values())
    share = high / seated if seated else None
    return {"years": rows, "entrants": sum(years[year]["entrants"] for year in YEARS), "seated": seated,
            "on_high_side": high, "share": round(share, 4) if share is not None else None, "line": LINE,
            "counted": counted, "high_end": (share >= LINE) if counted else None,
            "seats_from_the_top": {str(k): from_top[k] for k in sorted(from_top)},
            "recorded_entrants": {str(year): n for year, n in RECORDED.items()},
            "entrants_as_recorded": all(years[year]["entrants"] == RECORDED[year] for year in YEARS)}


def count(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN,
          *, read: lab.Variable | None = None) -> dict[str, Any]:
    """The registered count: every entrant's seat on the variable at the entry month's first decision."""
    read = read or lab.variables()[VARIABLE][1]
    days = first_decisions(monthly, span)
    years = {year: {"entrants": 0, "seated": 0, "high_side": 0} for year in YEARS}
    from_top: Counter[int] = Counter()
    for month, names in entries(monthly):
        row = years[month.year]
        row["entrants"] += len(names)
        day = days.get(month)
        if day is None:
            continue
        values = {s: v for s in monthly[month] if (v := read(market, s, day)) is not None}
        for symbol in names:
            placed = seat(values, symbol)
            if placed is None:
                continue
            position, ranked = placed
            row["seated"] += 1
            row["high_side"] += int(high_side(position, ranked))
            from_top[ranked - position + 1] += 1
    return {**read_table(years, from_top), "variable": VARIABLE, "cover_share": COVER_SHARE, "min_names": MIN_NAMES,
            "entry_years": list(YEARS), "reads_returns": False}


def without_value(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> bool:
    """True when the variable has no value for any member on any entry day: a series that was not loaded would
    otherwise read as a count that is not counted."""
    read = lab.variables()[VARIABLE][1]
    days = first_decisions(monthly, span)
    return not any(read(market, symbol, days[month]) is not None
                   for month, _ in entries(monthly) if month in days for symbol in monthly[month])


def _emit(body: Mapping[str, Any], market: xsb.Market) -> None:
    head = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": "count",
            "span": [d.isoformat() for d in SPAN],
            "reads": "inputs only: the entrants' seat on one variable among the ten, no return, no weight",
            **xsb.provenance(), "last_day_read": p1.last_day(market).isoformat()}
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_entrants", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("count",))
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    parser.add_argument("--members", type=Path, default=None, help="the recorded members-top10.json")
    args = parser.parse_args(argv)
    if args.members is None:
        print("refused: count needs --members", file=sys.stderr)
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
    if p1.last_day(market) > SPAN[1]:
        print("refused: the market reaches past the search span", file=sys.stderr)
        return EXIT_USAGE
    differ = td.members_differ(monthly, recorded.get("top10") or {})
    if differ:
        print(f"BLOCKED: the universe is not the recorded one in {len(differ)} month(s); nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    if without_value(market, monthly):
        print(f"BLOCKED: no value anywhere on the entry days for {VARIABLE}; nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    _emit(count(market, monthly), market)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
