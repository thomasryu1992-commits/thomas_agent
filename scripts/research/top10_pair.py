"""P2 on the top-10 book: the doors that read no return, and its one measurement.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` sections 246 (the doors) and 248 (the measurement), on the frame
of section 226 and the name written in section 228.7. ``doors`` computes no return of any book: it builds weekly
weights and counts, and stops. ``measure`` reads P2's return once, on the search span, and judges it on the ladder
(``top10_ladder``).

- **The score:** over the names the book can rank that week, the rank of the 30-day volume growth plus the reversed
  rank of the 30-day trade-size growth. The book sells the high side (:data:`LONG_HIGH`).
- **The names:** the month's ten after tail-out (``strategy_ladder.without_tail``) that have both legs' values, a
  30-day volatility and a beta. Every book the score is laid beside is built on those same names, less the ones
  without that book's own value.
- **Three doors, all on inputs:** the book stands (:data:`top10_book.STAND_SHARE` of a year's weekly decisions, each
  of :data:`top10_book.STAND_YEARS`); both legs have a value for :data:`COVER_SHARE` of the member-days of every year
  of the span; the weekly weights are not another book's (the size of the median cosine under :data:`OVERLAP_MAX`
  beside every book in :func:`beside`).
- **The Bitcoin offset is left out and Bitcoin's ranked seat is kept:** the weights that are compared are the two
  sides before the offset is added. On this book Bitcoin is a ranked name, so dropping the coin (what the 1 - 30
  books' check does with its hedge coin) would drop a seat as well.
- **A run that could not read its inputs is not a result:** a leg or a listed variable with no value anywhere in
  the span stops the command with nothing printed. A listed book that has values and was compared at fewer than
  :data:`MIN_COMPARED` decisions is a result: the overlap door is not passed.
- **The measurement** goes the way the recorded null books went: ``strategy_ladder.measure`` on the held-book
  engine, the whole book with its offset, weekly, the universe's recorded members. The side is the registered one
  and is never chosen from the data. A second run splits the same net by leg for the sheet; it is not a second
  measurement, and when its net is not the first run's the sheet is refused and the verdict stands.
- **What would drop the hypothesis beside the ladder** (the form's line 4): the price leg earns nothing, so that
  whatever the book makes is funding (:func:`price_carries`).
- **Never:** another form, window, leg, side or list of books after a count or a result; a second measurement; a
  control book built from one leg (its return would be a struck variable measured again).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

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
from scripts.research import top10_ladder as lad  # noqa: E402

SPEC = "TOP10_PAIR_P2_V0.1"
SPAN = sl.SPAN
LEGS = (("volume_growth_30", 1), ("trade_size_growth_30", -1))     # (registered variable, 1: its rank, -1: reversed)
LONG_HIGH = False                          # the high side of the score is sold
COVER_SHARE = 0.90                         # of a year's member-days both legs must have a value (section 226.2 (5))
OVERLAP_MAX = sl.LEAD_KIN_MAX              # a median cosine of this size, either sign, is that book again
MIN_COMPARED = lab.MIN_DECISIONS           # decisions a comparison needs; under it the door is not passed
STRUCK = 9                                 # the variables no book is built from on any tier (section 226.2 (4))
NEAREST = ("volume_growth_30", "trade_size_growth_30", "trade_size_30")   # the legs, and the form's nearest record

Scorer = Callable[[Mapping[str, Sequence[float]]], dict[str, float]]


# --- the score and the week's weights -------------------------------------------------------------------------------

def beside() -> tuple[str, ...]:
    """The books the score is laid beside: every variable struck on all tiers, by code, then :data:`NEAREST`."""
    struck = tuple(sorted(name for (tier, name) in lab.SPREAD_NO_BOOK if tier == "*"))
    if len(struck) != STRUCK:
        raise ValueError(f"the list struck on every tier holds {len(struck)} variables, not the registered {STRUCK}")
    return struck + tuple(name for name in NEAREST if name not in struck)


def ascending_ranks(values: Mapping[str, float]) -> dict[str, int]:
    """1 for the lowest value; equal values fall in name order."""
    return {s: position for position, s in enumerate(sorted(values, key=lambda s: (values[s], s)), start=1)}


def rank_sum(rows: Mapping[str, Sequence[float]]) -> dict[str, float]:
    """The registered score: each leg's rank over the given names, a reversed leg as (names + 1) less its rank,
    added. Names with the same sum are ordered by the book (by name)."""
    out = dict.fromkeys(rows, 0.0)
    for index, (_name, way) in enumerate(LEGS):
        ranks = ascending_ranks({s: row[index] for s, row in rows.items()})
        for s, rank in ranks.items():
            out[s] += rank if way > 0 else len(rows) + 1 - rank
    return out


def first_value(rows: Mapping[str, Sequence[float]]) -> dict[str, float]:
    """A book on one variable: the first reading is the score."""
    return {s: row[0] for s, row in rows.items()}


def last_value(rows: Mapping[str, Sequence[float]]) -> dict[str, float]:
    return {s: row[-1] for s, row in rows.items()}


def rankable(market: xsb.Market, members: Sequence[str], day: date,
             reads: Sequence[lab.Variable]) -> tuple[dict[str, list[float]], dict[str, float], dict[str, float]]:
    """The names the book can rank at ``day`` on ``reads``: the members after tail-out with every reading, a
    volatility and a beta. Returns their readings, volatilities and betas."""
    rows: dict[str, list[float]] = {}
    for symbol in sl.without_tail(market, members, day):
        row = [read(market, symbol, day) for read in reads]
        if all(v is not None for v in row):
            rows[symbol] = row
    vols = {s: bs.FEATURES["vol"](market, s, day, lab.LOOKBACK) for s in rows}
    betas = {s: (1.0 if s == sl.HEDGE else bs.FEATURES["beta"](market, s, day, lab.LOOKBACK)) for s in rows}
    kept = {s: row for s, row in rows.items() if vols.get(s) and betas.get(s) is not None}
    return kept, {s: vols[s] for s in kept}, {s: betas[s] for s in kept}


def week(market: xsb.Market, members: Sequence[str], day: date, reads: Sequence[lab.Variable], score: Scorer,
         *, long_high: bool, offset: bool) -> tuple[dict[str, float], dict[str, Any]]:
    """The book's weights at ``day`` on ``score`` of ``reads``. ``offset=False`` gives the two sides before the
    Bitcoin offset (every ranked seat kept, Bitcoin's among them): the weights the overlap door compares."""
    rows, vols, betas = rankable(market, members, day, reads)            # under MIN_NAMES the book gives a flat week
    weights, parts = tb.book_weights(score(rows), vols, betas if offset else dict.fromkeys(rows, 0.0),
                                     long_high=long_high)
    return ({s: w for s, w in weights.items() if w != 0.0} if not offset else weights), parts


def laid_beside(market: xsb.Market, members: Sequence[str], day: date, reads: Sequence[lab.Variable],
                read: lab.Variable) -> dict[str, float]:
    """Another variable's book for the overlap door: long its high side on the score's own names (those with every
    one of ``reads``) less the names without its value, the offset left out."""
    return week(market, members, day, [*reads, read], last_value, long_high=True, offset=False)[0]


def decisions(monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> list[tuple[date, Sequence[str]]]:
    """The book's weekly decisions in the months that have ten members (the days ``top10_book.standing`` counts)."""
    out = []
    for day in xsb.held_days(span[0], span[1] - timedelta(days=1)):
        members = monthly.get(date(day.year, day.month, 1), ())
        if members and sl.is_decision(bs.CADENCE, day, 1):
            out.append((day, members))
    return out


# --- the three doors ------------------------------------------------------------------------------------------------

def _span_years(span: tuple[date, date]) -> list[int]:
    return list(range(span[0].year, span[1].year + 1))


def standing(market: xsb.Market, monthly: Mapping[date, Sequence[str]], reads: Sequence[lab.Variable], score: Scorer,
             span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """How often the book on the score stands, by year, with the count of ranked names in the weeks it does."""
    years: dict[int, dict[str, Any]] = {}
    for day, members in decisions(monthly, span):
        row = years.setdefault(day.year, {"decisions": 0, "stood": 0, "names": {}})
        row["decisions"] += 1
        _, parts = week(market, members, day, reads, score, long_high=LONG_HIGH, offset=True)
        if parts:
            row["stood"] += 1
            row["names"][str(parts["names"])] = row["names"].get(str(parts["names"]), 0) + 1
    for row in years.values():
        row["share"] = round(row["stood"] / row["decisions"], 4)
    return {"years": {str(y): years[y] for y in sorted(years)}, "passes": stands(years)}


def stands(years: Mapping[int, Mapping[str, Any]]) -> bool:
    return all(y in years and years[y]["stood"] >= tb.STAND_SHARE * years[y]["decisions"] for y in tb.STAND_YEARS)


def coverage(market: xsb.Market, monthly: Mapping[date, Sequence[str]], reads: Sequence[lab.Variable],
             span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Of the member-days of each year (a member with a bar on the decision day: section 57.3's cell), the share
    where every leg has a value, and each leg's own share."""
    years: dict[int, dict[str, Any]] = {y: {"cells": 0, "filled": 0, "legs": [0] * len(reads)} for y in _span_years(span)}
    for day, members in decisions(monthly, span):
        row = years[day.year]
        for symbol in members:
            if (market.bars.get(symbol) or {}).get(day) is None:
                continue
            has = [read(market, symbol, day) is not None for read in reads]
            row["cells"] += 1
            row["filled"] += all(has)
            row["legs"] = [n + h for n, h in zip(row["legs"], has)]
    for row in years.values():
        row["share"] = round(row["filled"] / row["cells"], 4) if row["cells"] else None
        row["leg_shares"] = [round(n / row["cells"], 4) if row["cells"] else None for n in row.pop("legs")]
    return {"years": {str(y): years[y] for y in sorted(years)}, "passes": covers(years)}


def covers(years: Mapping[int, Mapping[str, Any]]) -> bool:
    """Every year of the span has cells and fills :data:`COVER_SHARE` of them; a year without a cell does not pass."""
    return bool(years) and all(row["cells"] > 0 and row["filled"] >= COVER_SHARE * row["cells"] for row in years.values())


def _cosine(a: Mapping[str, float], b: Mapping[str, float]) -> float | None:
    dot = sum(w * b.get(s, 0.0) for s, w in a.items())
    size = math.sqrt(sum(w * w for w in a.values())) * math.sqrt(sum(w * w for w in b.values()))
    return dot / size if size > 0 else None


def overlap(market: xsb.Market, monthly: Mapping[date, Sequence[str]], reads: Sequence[lab.Variable], score: Scorer,
            others: Mapping[str, lab.Variable], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The cosine of the score's weekly weights and each other book's, both without the offset, at every decision
    where both stand; the other book ranks the score's own names less those without its value. The door reads the
    size of each median."""
    alike: dict[str, list[float]] = {name: [] for name in others}
    legs: list[float] = []
    stood = 0
    for day, members in decisions(monthly, span):
        own, _ = week(market, members, day, reads, score, long_high=LONG_HIGH, offset=False)
        if not own:
            continue
        stood += 1
        if len(reads) == 2:
            rows, _, _ = rankable(market, members, day, reads)
            pair = lab.rank_correlation([(row[0], row[1]) for row in rows.values()])   # the two legs as read
            if pair is not None:
                legs.append(pair)
        for name, read in others.items():
            other = laid_beside(market, members, day, reads, read)
            if other and (value := _cosine(own, other)) is not None:
                alike[name].append(value)
    table = {name: {"decisions": len(v), "median": round(statistics.median(v), 4) if v else None,
                    "share_at_or_over": round(sum(1 for x in v if abs(x) >= OVERLAP_MAX) / len(v), 4) if v else None}
             for name, v in alike.items()}
    return {"decisions_with_a_book": stood, "beside": table, "threshold": OVERLAP_MAX, "min_compared": MIN_COMPARED,
            "leg_rank_correlation_median": round(statistics.median(legs), 4) if legs else None,
            "same_book_as": same_books(table), "not_compared": thin(table), "passes": apart(table)}


def same_books(table: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return sorted(k for k, v in table.items() if v["median"] is not None and abs(v["median"]) >= OVERLAP_MAX)


def thin(table: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return sorted(k for k, v in table.items() if v["decisions"] < MIN_COMPARED)


def apart(table: Mapping[str, Mapping[str, Any]]) -> bool:
    """Every listed book was compared over enough decisions and none is the score's book again."""
    return bool(table) and not same_books(table) and not thin(table)


def doors(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The registered run: P2's three doors, in the frame's order. All three are counted (they read inputs only);
    the outcome names the first that is not passed."""
    registry = lab.variables()
    reads = [registry[name][1] for name, _way in LEGS]
    body = {"standing": standing(market, monthly, reads, rank_sum, span),
            "coverage": coverage(market, monthly, reads, span),
            "overlap": overlap(market, monthly, reads, rank_sum, {name: registry[name][1] for name in beside()}, span)}
    closed = next((door for door in ("standing", "coverage", "overlap") if not body[door]["passes"]), None)
    return {**body, "outcome": "PASS" if closed is None else "CLOSED", "closed_at": closed, "reads_returns": False,
            "score": {"legs": [list(leg) for leg in LEGS], "long_high": LONG_HIGH, "beside": list(beside())}}


def without_values(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> list[str]:
    """The legs and listed variables with no value at any member-decision of the span: a series that was not loaded
    would otherwise read as a door that closed (no names to rank, or a book never compared)."""
    registry = lab.variables()
    days = decisions(monthly, span)
    names = dict.fromkeys([name for name, _way in LEGS] + list(beside()))
    return [name for name in names
            if not any(registry[name][1](market, symbol, day) is not None for day, members in days for symbol in members)]


# --- the one measurement (section 248) ------------------------------------------------------------------------------

def simulated(market: xsb.Market, monthly: Mapping[date, Sequence[str]], reads: Sequence[lab.Variable], score: Scorer,
              *, long_high: bool, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The book on ``score`` through the engine the null books went through, then once more split by leg. Returns
    the first run's report and rows, the weekly log, and the split run's rows. The split run only describes: when
    it fails its rows are empty and the reason is kept, and the first run stands as it is."""
    log: list[tuple[date, dict[str, Any]]] = []
    targets: dict[date, dict[str, float]] = {}

    def weigher(market_: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        if not members:
            return {}
        weights, parts = week(market_, members, day, reads, score, long_high=long_high, offset=True)
        log.append((day, parts))
        targets[day] = weights
        return weights

    def leg_of(symbol: str, decision: date) -> str:
        if symbol == sl.HEDGE:
            return lad.leg_name("bitcoin", symbol)
        return lad.leg_name("long" if targets.get(decision, {}).get(symbol, 0.0) > 0 else "short", symbol)

    seen: dict[str, Any] = {}

    def held(*args: Any, **kwargs: Any) -> Any:
        seen["sim"] = sl.simulate_held(*args, **kwargs)
        return seen["sim"]

    report = sl.measure(market, weigher, span, simulate=held, monthly=monthly)
    daily, first_log = seen["sim"]["daily"], list(log)
    again = lad.report(daily, span)
    if any(report[key] != again[key] for key in report):
        raise ValueError("the ladder module does not read the rows as strategy_ladder.measure does")
    log.clear()
    try:
        split, failed = sl.simulate_held(market, bs.CADENCE, monthly, start=span[0], end=span[1], weigher=weigher,
                                         leg_of=leg_of)["daily"], None
    except Exception as error:      # the verdict's rows are already in hand
        split, failed = {}, f"{type(error).__name__}: {error}"
    return {"report": report, "daily": daily, "log": first_log, "legs_daily": split, "split_failed": failed}


def price_carries(daily: Mapping[date, Mapping[str, float]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The form's line 4, sign (c): the hypothesis is a price reversal, so the price leg must earn. Read on the
    measurement's own rows at the held share (``strategy_ladder.book_legs``: complete months, on total position, the
    percent as it prints it, to four places); at or under zero the sign shows and the hypothesis is dropped
    whatever the ladder says."""
    price = sl.book_legs(lad.scaled(daily), span)["annual_pct"]["price"]
    return {"price_annual_pct": price, "shows": price is None or price <= 0}


def _rows(daily: Mapping[date, Mapping[str, Any]]) -> dict[str, Any]:
    return {day.isoformat(): {k: (v if k != "legs" else dict(sorted(v.items()))) for k, v in row.items()}
            for day, row in sorted(daily.items())}


def measure_p2(market: xsb.Market, monthly: Mapping[date, Sequence[str]], fixed: Mapping[str, Mapping[str, Any]],
               span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The registered measurement: P2 once on the span, the four rungs, line 4's sign, then the sheet. The verdict
    is written before the sheet and does not depend on it. Both runs' rows and the weekly log are kept in the
    output, so anything read later comes from the file and never from another simulation."""
    registry = lab.variables()
    reads = [registry[name][1] for name, _way in LEGS]
    run = simulated(market, monthly, reads, rank_sum, long_high=LONG_HIGH, span=span)
    ladder = lad.verdict(run["daily"], lad.null_sharpes(fixed), span, candidates=1)
    sign = price_carries(run["daily"], span)
    passes = ladder["passes"] and not sign["shows"]
    body = {"outcome": "PASS" if passes else "CLOSED", "ladder": ladder, "line4_price_carries": sign,
            "closed_by": ladder["missed"] + (["line4_price_carries"] if sign["shows"] else []),
            "score": {"legs": [list(leg) for leg in LEGS], "long_high": LONG_HIGH}, "candidates_this_round": 1}
    try:
        body["sheet"] = lad.sheet(run["daily"], run["legs_daily"], run["log"], fixed, span)
    except Exception as error:      # the sheet describes; it never takes the verdict down with it
        body["sheet"] = {"refused": f"the sheet could not be built: {type(error).__name__}: {error}"}
    if run["split_failed"]:
        body["sheet"]["split_failed"] = run["split_failed"]
    body["rows"] = {"daily": _rows(run["daily"]), "legs_daily": _rows(run["legs_daily"]),
                    "log": [[day.isoformat(), parts] for day, parts in run["log"]]}
    return body


# --- the commands ---------------------------------------------------------------------------------------------------

READS = {"doors": "inputs only: weights and counts, no return",
         "measure": "P2's return on the search span, once; the recorded null file"}


def _emit(body: Mapping[str, Any], market: xsb.Market, command: str) -> None:
    head = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": command,
            "span": [d.isoformat() for d in SPAN], "reads": READS[command],
            **xsb.provenance(), "last_day_read": lab.last_day(market).isoformat()}
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_pair", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("doors", "measure"))
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    parser.add_argument("--members", type=Path, default=None, help="the recorded members-top10.json")
    parser.add_argument("--null", type=Path, default=None, help="measure: the recorded top10book/null.json")
    args = parser.parse_args(argv)
    needs = ("members", "null") if args.command == "measure" else ("members",)
    missing = [f"--{name}" for name in needs if getattr(args, name) is None]
    if missing:
        print(f"refused: {args.command} needs {', '.join(missing)}", file=sys.stderr)
        return EXIT_USAGE
    try:
        recorded = json.loads(args.members.read_text(encoding="utf-8"))
        fixed = lad.read_null(args.null) if args.command == "measure" else None
    except (OSError, ValueError) as error:
        print(f"refused: cannot read an input file: {error}", file=sys.stderr)
        return EXIT_USAGE
    if not xsb._in_sandbox():
        print("refused: runs in the research sandbox only (scripts/research/sandbox_run.sh)", file=sys.stderr)
        return EXIT_USAGE
    cache = args.cache or Path(os.environ.get("RESEARCH_CACHE", str(Path.home() / "research" / "cache")))
    market = lab.hold(cache, attach=False, flow=True)
    if market is None:
        print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
        return EXIT_BLOCKED
    if lab.last_day(market) > SPAN[1]:
        print("refused: the market reaches past the search span", file=sys.stderr)
        return EXIT_USAGE
    monthly = td.monthly_top10(market)
    differ = td.members_differ(monthly, recorded.get("top10") or {})
    if differ:
        print(f"BLOCKED: the universe is not the recorded one in {len(differ)} month(s); nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    empty = without_values(market, monthly)
    if empty:
        print(f"BLOCKED: no value anywhere in the span for {', '.join(empty)}; nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    body = doors(market, monthly) if fixed is None else measure_p2(market, monthly, fixed)
    _emit(body, market, args.command)
    return EXIT_OK if body["outcome"] == "PASS" else EXIT_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
