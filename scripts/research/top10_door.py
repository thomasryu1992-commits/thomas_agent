"""The top-10 door: how large a planted effect a weekly book over the month's top ten by volume shows.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` sections 214 (the draft) and 215 (this registration). A tool round
in the shape of sections 60, 81 and 82: **no registered variable is read.** Returns come only from random-variable
books (the null) and from planted variables that read the next week by construction. The span is the search span.

- **Universe:** each month's first ten by trailing volume (section 145), ``cross_section_basket.universe_at`` with
  ``top_n=10``, as ``members-top10.json`` was built. A month with fewer than ten has no book.
- **Book:** the recorded top tier's path with two minimums of this tier's own (:data:`T10_MIN_NAMES`,
  :data:`T10_MIN_SIDE`); the shared constants are untouched. Three forms in a fixed order (:data:`FORMS`): the first
  whose book stands in at least :data:`STAND_SHARE` of the weekly decisions in each of :data:`STAND_YEARS` is the one
  every book of the round is built in. The choice reads how often the book stands and nothing it earns.
- **Planted:** section 81's shape over the ten members, with noise drawn once per coin (``fixed``) and redrawn every
  week (``week``).
- **Reach:** a seed reaches when its book clears the entry rule, its largest drawdown on total position is shallower
  than :data:`DRAWDOWN_LINE`, and its p against the null is under :data:`P_LINE`. The routing line is
  :data:`REACH_SHARE` of the seeds at a size no larger than :data:`REACH_SIZE`.
- **Never:** another size, seed, form, minimum or line after a count or a result; a real variable through this book.
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import os
import random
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
from scripts.research import funding_basis as fb  # noqa: E402
from scripts.research import signal_lab as lab  # noqa: E402
from scripts.research import strategy_ladder as sl  # noqa: E402

SPEC = "TOP10_DOOR_V0.1"
SPAN = sl.SPAN
TOP = 10
FORMS = ("L9T", "L9", "L8")                # tried in this order: the funding filter and tail-out, no tail-out, neither
T10_MIN_NAMES = 6                          # usable coins a decision needs before this tier's book ranks them
T10_MIN_SIDE = 3                           # coins a side needs after the funding filter, or the book is flat
STAND_SHARE = 0.80                         # of a year's weekly decisions the book must stand at
STAND_YEARS = (2021, 2022, 2023, 2024)     # 2020 has a book from May only and is not read at this door
NULLS = 600                                # random-variable books, half redrawn weekly and half fixed per coin
NULL_SEED = 7000                           # the null's own seeds: the stored sweeps use 1000 + k
NULL_CHECK = 5                             # stored null books of each kind rebuilt in every chunk
KINDS = ("fixed", "week")                  # the planted noise: drawn once per coin, or redrawn every week
SIZES = sl.SENS_SIZES
SEEDS = sl.SENS_SEEDS
TOOK = (0.7, 1.1)                          # the median rank correlation as a share of the size, from TOOK_FROM up
TOOK_FROM = 0.05
SIDE_FROM, SIDE_MIN = 0.10, 95             # from this size up, at least this many seeds are long the high side
DRAWDOWN_LINE = -0.30                      # section 156.2: at or deeper than this falls
P_LINE = 0.05                              # the ladder's control line for one registered hypothesis
REACH_SHARE = sl.SENS_SHARE                # of the seeds
REACH_SIZE = 0.10                          # sections 81 and 82's line: a size the map could show
NULL_DRAWDOWN_SHARE = 0.5                  # over this share of null books past the drawdown line: the form binds


# --- the universe ---------------------------------------------------------------------------------------------------

def monthly_top10(market: xsb.Market, span: tuple[date, date] = SPAN) -> dict[date, list[str]]:
    """Each month's first ten by trailing volume, read before the month starts; empty for a month with fewer."""
    start = date(span[0].year, span[0].month, 1) - timedelta(days=1)
    months = xsb.universes(market, top_n=TOP, start=start, end=span[1])
    return {date(m.year, m.month, 1): (list(members) if len(members) == TOP else []) for m, members in months.items()}


def members_differ(monthly: Mapping[date, Sequence[str]], recorded: Mapping[str, Sequence[str]]) -> list[str]:
    """The months whose ten names are not the recorded ten (``members-top10.json``); empty when the lists hold."""
    out = []
    for month in sorted(monthly):
        ours, theirs = sorted(monthly[month]), sorted(recorded.get(month.isoformat(), ()))
        if (ours or len(theirs) == TOP) and ours != (theirs if len(theirs) == TOP else []):
            out.append(month.isoformat())
    return out


# --- the book -------------------------------------------------------------------------------------------------------

def book(form: str, read: lab.Variable, direction: Callable[[date], int]) -> Callable[..., dict[str, float]]:
    """The tier's weigher in one of :data:`FORMS`: the recorded risk-matched book with this tier's two minimums."""
    if form not in FORMS:
        raise ValueError(f"unknown form {form!r}; the registered forms are {', '.join(FORMS)}")
    build = functools.partial(sl.risk_book, funding_aware=form != "L8", min_names=T10_MIN_NAMES, min_side=T10_MIN_SIDE)
    return (sl.tail_out(build) if form == "L9T" else build)(read, direction)


def _usable(market: xsb.Market, members: Sequence[str], day: date, form: str, read: lab.Variable) -> int:
    kept = sl.without_tail(market, members, day) if form == "L9T" else members
    count = 0
    for symbol in kept:
        if read(market, symbol, day) is None:
            continue
        vol = bs.FEATURES["vol"](market, symbol, day, lab.LOOKBACK)
        beta = 1.0 if symbol == sl.HEDGE else bs.FEATURES["beta"](market, symbol, day, lab.LOOKBACK)
        count += bool(vol) and beta is not None
    return count


def standing(market: xsb.Market, monthly: Mapping[date, Sequence[str]], form: str, read: lab.Variable,
             span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """How often the book stands, by year, how many usable names it ranks when it does (``names``), and why it is
    flat when it is: too few usable names, or a side under the minimum after the funding filter. Weights only: no
    return of any book is computed."""
    weigher = book(form, read, lambda _day: 1)
    years: dict[int, dict[str, Any]] = {}
    for day in xsb.held_days(span[0], span[1] - timedelta(days=1)):
        members = monthly.get(date(day.year, day.month, 1), ())
        if not members or not sl.is_decision(bs.CADENCE, day, 1):
            continue
        row = years.setdefault(day.year, {"decisions": 0, "stood": 0, "flat_names": 0, "flat_side": 0, "names": {}})
        row["decisions"] += 1
        usable = _usable(market, members, day, form, read)
        if weigher(market, members, day, bs.CADENCE):
            row["stood"] += 1
            row["names"][str(usable)] = row["names"].get(str(usable), 0) + 1
        else:
            row["flat_names" if usable < T10_MIN_NAMES else "flat_side"] += 1
    for row in years.values():
        row["share"] = round(row["stood"] / row["decisions"], 4)
    passes = all(y in years and years[y]["stood"] >= STAND_SHARE * years[y]["decisions"] for y in STAND_YEARS)
    return {"years": {str(y): years[y] for y in sorted(years)}, "passes": passes}


def choose_form(market: xsb.Market, monthly: Mapping[date, Sequence[str]], read: lab.Variable,
                span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """:data:`FORMS` counted in order until one stands; the later ones are not counted."""
    counted: dict[str, Any] = {}
    for form in FORMS:
        counted[form] = standing(market, monthly, form, read, span)
        if counted[form]["passes"]:
            return {"form": form, "forms": counted}
    return {"form": None, "forms": counted}


# --- one book, measured ---------------------------------------------------------------------------------------------

def one_book(market: xsb.Market, monthly: Mapping[date, Sequence[str]], form: str, read: lab.Variable,
             span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """``read`` built into the tier's book by the sweep's rule (long the side its own mean weekly rank correlation
    names), held weekly at the engine's costs; with the largest drawdown on total position (section 156.2) and the
    share of decisions the book stood at."""
    ics = sl.decision_ics(market, read, monthly, span)
    if len(ics) < lab.MIN_DECISIONS:
        return {"skipped": "ranked at too few decisions"}
    mean = statistics.fmean(ics.values())
    way = 1 if mean > 0 else -1
    inner = book(form, read, lambda _day: way)
    seen: dict[str, Any] = {"asked": 0, "stood": 0}

    def weigher(market_: xsb.Market, members: Sequence[str], day: date, signal: str, **kwargs: Any) -> dict[str, float]:
        weights = inner(market_, members, day, signal, **kwargs)
        if members:
            seen["asked"] += 1
            seen["stood"] += bool(weights)
        return weights

    def held(*args: Any, **kwargs: Any) -> Any:
        seen["sim"] = sl.simulate_held(*args, **kwargs)
        return seen["sim"]

    report = sl.measure(market, weigher, span, simulate=held, monthly=monthly)
    worst = fb.max_drawdown({day: row["net"] / bs.POSITION_TOTAL for day, row in seen["sim"]["daily"].items()})
    return {"long": "high" if way > 0 else "low", "mean_rank_correlation": round(mean, 4), "decisions_ranked": len(ics),
            "annual_sharpe": report["annual_sharpe"], "total_position_annual_pct": report["total_position_annual_pct"],
            "clears_entry": report["clears_entry"], "max_drawdown": worst, "cost_pct": report["cost_pct"],
            "funding_pct": report["funding_pct"], "negative_years": report["stability"]["negative_years"],
            "stood_share": round(seen["stood"] / seen["asked"], 4) if seen["asked"] else None}


def within_drawdown(row: Mapping[str, Any]) -> bool:
    worst = row.get("max_drawdown")
    return worst is not None and worst > DRAWDOWN_LINE


def targets(row: Mapping[str, Any]) -> bool:
    """The three targets: the entry rule (annual Sharpe and the yearly return on total position) and the drawdown."""
    return bool(row.get("clears_entry")) and within_drawdown(row)


def p_value(sharpe: float | None, nulls: Sequence[float]) -> float | None:
    return None if sharpe is None else (1 + sum(1 for v in nulls if v >= sharpe)) / (1 + len(nulls))


def reaches(row: Mapping[str, Any]) -> bool:
    return targets(row) and row.get("p") is not None and row["p"] < P_LINE


# --- the null -------------------------------------------------------------------------------------------------------

def null_variables(count: int = NULLS) -> dict[str, lab.Variable]:
    """This round's random variables, half redrawn weekly and half fixed per coin, on seeds no stored sweep uses."""
    half = count // 2
    out = {f"t10_week_{k:03d}": lab._control("week", NULL_SEED + k) for k in range(half)}
    out.update({f"t10_fixed_{k:03d}": lab._control("fixed", NULL_SEED + k) for k in range(count - half)})
    return out


def null_books(market: xsb.Market, monthly: Mapping[date, Sequence[str]], form: str,
               names: Sequence[str] | None = None, span: tuple[date, date] = SPAN) -> dict[str, dict[str, Any]]:
    variables = null_variables()
    return {name: one_book(market, monthly, form, variables[name], span) for name in (names or variables)}


def null_sharpes(books: Mapping[str, Mapping[str, Any]]) -> list[float]:
    return sorted(b["annual_sharpe"] for b in books.values() if b.get("annual_sharpe") is not None)


def null_check(market: xsb.Market, monthly: Mapping[date, Sequence[str]], form: str,
               stored: Mapping[str, Mapping[str, Any]], span: tuple[date, date] = SPAN) -> list[str]:
    """The first stored null books of each kind built again; the names whose rows differ (empty: the file holds)."""
    names = [f"t10_{kind}_{k:03d}" for kind in ("week", "fixed") for k in range(NULL_CHECK)]
    again = null_books(market, monthly, form, names, span)
    return [name for name in names if again[name] != stored.get(name)]


def false_alarm_range(books: Mapping[str, Mapping[str, Any]], kind: str, *, seeds: int | None = None,
                      tail: float = sl.TOP_SENS_TAIL) -> tuple[int, int]:
    """Section 82's rule on this null: at size 0 a planted variable is of the null's own ``kind``, so the rate is the
    share of that half's books whose p against the whole null is under 0.05; each binomial tail is at most ``tail``."""
    seeds = SEEDS if seeds is None else seeds
    pooled = null_sharpes(books)
    half = [b["annual_sharpe"] for name, b in books.items()
            if name.startswith(f"t10_{kind}_") and b.get("annual_sharpe") is not None]
    rate = sum(1 for v in half if p_value(v, pooled) < 0.05) / len(half)
    mass = [math.comb(seeds, k) * rate ** k * (1 - rate) ** (seeds - k) for k in range(seeds + 1)]
    low = max(k for k in range(seeds + 1) if sum(mass[:k]) <= tail)
    high = min(k for k in range(seeds + 1) if sum(mass[k + 1:]) <= tail)
    return low, high


# --- the planted variable -------------------------------------------------------------------------------------------

def planted(monthly: Mapping[date, Sequence[str]], rho: float, seed: int, kind: str) -> lab.Variable:
    """``rho`` times the normal score of the coin's next-week return among the month's ten, plus noise: drawn once
    per coin (``fixed``) or again at every day it is read (``week``). It reads the future by construction: never
    registered, never beside a real variable."""
    if kind not in KINDS:
        raise ValueError(f"unknown noise {kind!r}; the registered kinds are {', '.join(KINDS)}")
    scores: dict[date, dict[str, float]] = {}
    noise: dict[Any, float] = {}
    keep = math.sqrt(1.0 - rho * rho)

    def read(market: xsb.Market, symbol: str, day: date) -> float | None:
        if day not in (market.bars.get(symbol) or {}):
            return None
        if day not in scores:
            forward = {s: r for s in monthly.get(date(day.year, day.month, 1), ())
                       if (r := lab.forward_return(market, s, day, lab.HORIZONS[0])) is not None}
            scores[day] = sl._normal_scores(forward) if rho and forward else {}
        key = symbol if kind == "fixed" else (symbol, day)
        if key not in noise:
            tag = f"plant10:{seed}:{symbol}" if kind == "fixed" else f"plant10w:{seed}:{symbol}:{day.isoformat()}"
            noise[key] = random.Random(tag).gauss(0.0, 1.0)
        return rho * scores[day].get(symbol, 0.0) + keep * noise[key]
    return read


def plant_run(market: xsb.Market, monthly: Mapping[date, Sequence[str]], form: str,
              stored: Mapping[str, Mapping[str, Any]], kind: str, seeds: range,
              span: tuple[date, date] = SPAN, *, sizes: Sequence[float] = SIZES) -> dict[str, Any]:
    """Seeds ``seeds`` of one noise kind at every size, each beside the stored null. Nothing is counted unless the
    first stored null books build again unchanged."""
    if seeds.start < 0 or seeds.stop > SEEDS:
        raise ValueError(f"seeds run 0 .. {SEEDS - 1}")
    differ = null_check(market, monthly, form, stored, span)
    if differ:
        return {"refused": f"stored null books differ when built again: {differ}"}
    nulls = null_sharpes(stored)
    rows = []
    for seed in seeds:
        for size in sizes:
            row = one_book(market, monthly, form, planted(monthly, size, seed, kind), span)
            rows.append({"kind": kind, "seed": seed, "size": size, **row, "p": p_value(row.get("annual_sharpe"), nulls)})
    return {"kind": kind, "seeds": [seeds.start, seeds.stop], "form": form, "null_books": len(nulls),
            "null_checked": 2 * NULL_CHECK, "rows": rows}


# --- the reading ----------------------------------------------------------------------------------------------------

def _median(values: Sequence[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return round(statistics.median(kept), 4) if kept else None


def reading(null: Mapping[str, Any], chunks: Sequence[Mapping[str, Any]], *, sizes: Sequence[float] = SIZES) -> dict[str, Any]:
    """The chunks together: per noise kind and size, the seeds that reach (the three targets and p under
    :data:`P_LINE`), the doors (size-0 false alarms inside the range of the matching null half; the plant took), the
    bracket around :data:`REACH_SHARE`, and the registered outcome when every door passes. When a door does not
    pass, only the doors' own values are returned."""
    form, books = null.get("form"), null.get("books") or {}
    if form not in FORMS or len(books) != NULLS or any(b.get("annual_sharpe") is None for b in books.values()):
        raise ValueError(f"the null file must hold {NULLS} measured books in one of the registered forms")
    if any(c.get("form") != form for c in chunks):
        raise ValueError("a chunk was built in another form than the null")
    rows = [r for c in chunks for r in c["rows"]]
    want = {(kind, seed, size) for kind in KINDS for seed in range(SEEDS) for size in sizes}
    if len(rows) != len(want) or {(r["kind"], r["seed"], r["size"]) for r in rows} != want:
        raise ValueError(f"the chunks must hold seeds 0 .. {SEEDS - 1} once each at every size for {' and '.join(KINDS)}")
    pooled = null_sharpes(books)
    kinds: dict[str, Any] = {}
    for kind in KINDS:
        per_size: dict[str, Any] = {}
        shares: dict[float, float] = {}
        took = True
        for size in sizes:
            at = [r for r in rows if r["kind"] == kind and r["size"] == size]
            reached = sum(1 for r in at if reaches(r))
            shares[size] = reached / len(at)
            median_ic = _median([r.get("mean_rank_correlation") for r in at])
            high = sum(1 for r in at if r.get("long") == "high")
            if size >= TOOK_FROM:
                took = took and median_ic is not None and TOOK[0] * size <= median_ic <= TOOK[1] * size
            if size >= SIDE_FROM:
                took = took and high >= SIDE_MIN
            per_size[f"{size:g}"] = {
                "reach": reached, "targets": sum(1 for r in at if targets(r)),
                "entry_but_drawdown": sum(1 for r in at if r.get("clears_entry") and not within_drawdown(r)),
                "p_under_0.05": sum(1 for r in at if r.get("p") is not None and r["p"] < 0.05),
                "above_every_null": sum(1 for r in at if r.get("annual_sharpe") is not None and r["annual_sharpe"] > pooled[-1]),
                "skipped": sum(1 for r in at if r.get("skipped")), "long_high": high,
                "median_sharpe": _median([r.get("annual_sharpe") for r in at]),
                "median_total_position_annual_pct": _median([r.get("total_position_annual_pct") for r in at]),
                "median_max_drawdown": _median([r.get("max_drawdown") for r in at]),
                "median_cost_pct": _median([r.get("cost_pct") for r in at]),
                "median_rank_correlation": median_ic, "median_stood_share": _median([r.get("stood_share") for r in at])}
        alarms = per_size[f"{0.0:g}"]["p_under_0.05"]
        low, high_alarms = false_alarm_range(books, kind)
        bracket = sl.sens_bracket(shares, share=REACH_SHARE)
        kinds[kind] = {"sizes": per_size, "false_alarms": alarms, "false_alarms_range": [low, high_alarms],
                       "false_alarms_within": low <= alarms <= high_alarms, "plant_took": took, "bracket": bracket,
                       "reaches_line": bracket["at_or_over"] is not None and bracket["at_or_over"] <= REACH_SIZE}
    deep = sum(1 for b in books.values() if not within_drawdown(b))
    null_summary = {"books": len(books), "mean_sharpe": round(statistics.fmean(pooled), 4),
                    "p95_sharpe": pooled[min(len(pooled) - 1, math.ceil(0.95 * len(pooled)) - 1)], "max_sharpe": pooled[-1],
                    "targets": sum(1 for b in books.values() if targets(b)), "past_drawdown_line": deep,
                    "median_max_drawdown": _median([b.get("max_drawdown") for b in books.values()]),
                    "median_stood_share": _median([b.get("stood_share") for b in books.values()])}
    doors = all(k["false_alarms_within"] and k["plant_took"] for k in kinds.values())
    if not doors:
        # A door did not pass: nothing is read (section 214.4), so only the doors' own values leave this function.
        # The first run printed every size's reach and returns on a refusal, and they were seen (section 216.4).
        took = {kind: {"false_alarms": k["false_alarms"], "false_alarms_range": k["false_alarms_range"],
                       "false_alarms_within": k["false_alarms_within"], "plant_took": k["plant_took"],
                       "took": {size: {"median_rank_correlation": row["median_rank_correlation"], "long_high": row["long_high"]}
                                for size, row in k["sizes"].items()}}
                for kind, k in kinds.items()}
        return {"form": form, "seeds": SEEDS, "kinds": took, "doors_pass": False, "outcome": None}
    outcome = ("weekly_noise_reaches" if kinds["week"]["reaches_line"]
               else "fixed_noise_only" if kinds["fixed"]["reaches_line"] else "neither_reaches")
    return {"form": form, "seeds": SEEDS, "reach_share": REACH_SHARE, "reach_size": REACH_SIZE, "kinds": kinds,
            "null": null_summary, "doors_pass": doors, "outcome": outcome,
            "form_binds_on_drawdown": deep > NULL_DRAWDOWN_SHARE * len(books)}


# --- commands -------------------------------------------------------------------------------------------------------

def _load(path: Path | None) -> Any:
    return None if path is None else json.loads(path.read_text(encoding="utf-8"))


def _emit(body: Mapping[str, Any], command: str, market: xsb.Market | None = None) -> None:
    head: dict[str, Any] = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": command,
                            "span": [d.isoformat() for d in SPAN], "reads": "random and planted variables only"}
    if market is not None:
        head.update({**xsb.provenance(), "last_day_read": lab.last_day(market).isoformat()})
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_door", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("counts", "null", "plant", "reading"))
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    parser.add_argument("--members", type=Path, default=None, help="counts: the recorded members-top10.json")
    parser.add_argument("--counts", type=Path, default=None, help="null: the counts output that names the form")
    parser.add_argument("--null", type=Path, default=None, help="plant, reading: this round's null file")
    parser.add_argument("--kind", choices=KINDS, default=None, help="plant: the planted noise")
    parser.add_argument("--seeds", default=None, help="plant: A:B within 0:100")
    parser.add_argument("--records", default=None, help="reading: the chunk files, comma separated")
    args = parser.parse_args(argv)
    if args.command == "reading":
        if args.null is None or not args.records:
            print("refused: reading needs --null and --records", file=sys.stderr)
            return EXIT_USAGE
        try:
            body = reading(_load(args.null), [_load(Path(f)) for f in args.records.split(",")])
        except (OSError, ValueError, KeyError) as error:
            print(f"refused: {error}", file=sys.stderr)
            return EXIT_USAGE
        _emit(body, args.command)
        return EXIT_OK if body["doors_pass"] else EXIT_BLOCKED
    if not xsb._in_sandbox():
        print("refused: runs in the research sandbox only (scripts/research/sandbox_run.sh)", file=sys.stderr)
        return EXIT_USAGE
    seeds = None
    if args.command == "counts" and args.members is None:
        print("refused: counts needs --members, the recorded members-top10.json", file=sys.stderr)
        return EXIT_USAGE
    if args.command == "null" and args.counts is None:
        print("refused: null needs --counts, the counts output", file=sys.stderr)
        return EXIT_USAGE
    if args.command == "plant":
        if args.null is None or args.kind is None or args.seeds is None:
            print("refused: plant needs --null, --kind and --seeds A:B", file=sys.stderr)
            return EXIT_USAGE
        try:
            first, last = (int(x) for x in args.seeds.split(":"))
            seeds = range(first, last)
            if seeds.start < 0 or seeds.stop > SEEDS or not seeds:
                raise ValueError
        except ValueError:
            print(f"refused: --seeds is A:B within 0:{SEEDS}", file=sys.stderr)
            return EXIT_USAGE
    try:
        given = _load(args.members if args.command == "counts" else args.counts if args.command == "null" else args.null)
    except (OSError, ValueError) as error:
        print(f"refused: cannot read the input file: {error}", file=sys.stderr)
        return EXIT_USAGE
    form = None if args.command == "counts" else given.get("form")
    if args.command != "counts" and form not in FORMS:
        print("refused: the input file names no registered form (counts did not pass, or it is another file)", file=sys.stderr)
        return EXIT_USAGE
    if args.command == "plant" and (len(given.get("books") or {}) != NULLS
                                    or any(b.get("annual_sharpe") is None for b in given["books"].values())):
        print(f"refused: --null is not this round's {NULLS} measured null books", file=sys.stderr)
        return EXIT_USAGE
    cache = args.cache or Path(os.environ.get("RESEARCH_CACHE", str(Path.home() / "research" / "cache")))
    market = lab.hold(cache, attach=False)
    if market is None:
        print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
        return EXIT_BLOCKED
    if lab.last_day(market) > SPAN[1]:
        print("refused: the market reaches past the search span", file=sys.stderr)
        return EXIT_USAGE
    monthly = monthly_top10(market)
    if args.command == "counts":
        differ = members_differ(monthly, given.get("top10") or {})
        body: dict[str, Any] = {"members_differ": differ, "months_with_ten": sum(1 for m in monthly.values() if m)}
        if not differ:
            body.update(choose_form(market, monthly, null_variables()["t10_fixed_000"]))
        _emit({"form": None, **body}, args.command, market)
        return EXIT_OK if body.get("form") else EXIT_BLOCKED
    if args.command == "null":
        _emit({"form": form, "books": null_books(market, monthly, form)}, args.command, market)
        return EXIT_OK
    body = plant_run(market, monthly, form, given["books"], args.kind, seeds)
    _emit({"null_file_measured_at": given.get("measured_at"), **body}, args.command, market)
    return EXIT_BLOCKED if body.get("refused") else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
