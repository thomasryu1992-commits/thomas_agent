"""The top-10 book and the one measurement of its null.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` sections 217 - 222 (the book, row by row), 223 (the draft) and 224
(this registration). The book is not a factor: it holds what a ranking variable says and has none of its own.
**No registered variable is read here.** Returns come only from random-variable books.

- **Universe:** each month's first ten by trailing volume, Bitcoin among them (sections 145, 220).
- **Names:** the members left after tail-out (``strategy_ladder.without_tail``), ranked by the variable; under
  :data:`MIN_NAMES` the week is flat. There is no funding filter: funding is paid in the returns.
- **Sides and weights:** long above the middle rank and short below it (the exact middle name of an odd count sits
  out); inside a side, shares in proportion to one over the 30-day volatility, none above :data:`NAME_CAP`; each side
  sums to one. The book's leftover sensitivity to Bitcoin is offset in Bitcoin, on the seat its own rank gave it, so
  Bitcoin's position can pass the cap.
- **The one value this measurement fixes:** the share of the registered size the book is held at,
  ``min(1, TARGET_VOLATILITY / sigma)``, ``sigma`` the median annual volatility of the :data:`NULLS` null books
  (monthly net over the span's complete months, on total position). Everything else is reported as a fact.
- **Never:** another seed, form or value after a count or a result; a real variable through these commands; the
  share recomputed from a candidate's returns.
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
from scripts.research import funding_basis as fb  # noqa: E402
from scripts.research import signal_lab as lab  # noqa: E402
from scripts.research import strategy_ladder as sl  # noqa: E402
from scripts.research import top10_door as td  # noqa: E402

SPEC = "TOP10_BOOK_V0.1"
SPAN = sl.SPAN
MIN_NAMES = 6                              # ranked names a week needs, or the book is flat (section 220)
NAME_CAP = 0.40                            # the most of one side a ranked name may be (section 219)
TARGET_VOLATILITY = 0.15                   # the entry return over the entry Sharpe (section 221)
STAND_SHARE = 0.80                         # of a year's weekly decisions the book must stand at
STAND_YEARS = (2021, 2022, 2023, 2024)
NULLS = 600                                # random-variable books, half redrawn weekly and half fixed per coin
NULL_SEED = 8000                           # this measurement's own seeds (the door's null used 7000 + k)
NULL_CHECK = 5                             # null books of each kind rebuilt by a separate run
KINDS = ("week", "fixed")
DRAWDOWN_LINE = td.DRAWDOWN_LINE


# --- the book -------------------------------------------------------------------------------------------------------

def inverse_volatility_shares(vols: Mapping[str, float], cap: float = NAME_CAP) -> dict[str, float]:
    """One side's shares in proportion to one over each name's volatility, none above ``cap``, summing to one; equal
    shares when the side is too small for the cap to be met."""
    if not vols:
        return {}
    if len(vols) * cap < 1:
        return dict.fromkeys(vols, 1 / len(vols))
    fixed: dict[str, float] = {}
    free = {s: 1.0 / v for s, v in vols.items()}
    while free:
        room = 1 - cap * len(fixed)
        total = sum(free.values())
        over = [s for s, v in free.items() if v / total * room > cap + 1e-12]
        if not over:
            return {**dict.fromkeys(fixed, cap), **{s: v / total * room for s, v in free.items()}}
        for s in over:
            fixed[s] = free.pop(s)
    return dict.fromkeys(fixed, cap)


def book_weights(values: Mapping[str, float], vols: Mapping[str, float], betas: Mapping[str, float],
                 *, long_high: bool) -> tuple[dict[str, float], dict[str, Any]]:
    """The week's weights and what they are made of: the ranked names, the names held, the size of the Bitcoin
    offset and Bitcoin's whole position. Empty under :data:`MIN_NAMES` usable names."""
    usable = {s: v for s, v in values.items() if vols.get(s) and betas.get(s) is not None}
    if len(usable) < MIN_NAMES:
        return {}, {}
    order = sorted(usable, key=lambda s: (usable[s], s))
    middle = (len(order) + 1) / 2
    above = [s for position, s in enumerate(order, start=1) if position > middle]
    below = [s for position, s in enumerate(order, start=1) if position < middle]
    longs, shorts = (above, below) if long_high else (below, above)
    weights = dict(inverse_volatility_shares({s: vols[s] for s in longs}))
    weights.update({s: -w for s, w in inverse_volatility_shares({s: vols[s] for s in shorts}).items()})
    exposure = sum(w * betas[s] for s, w in weights.items())
    weights[sl.HEDGE] = weights.get(sl.HEDGE, 0.0) - exposure
    return weights, {"names": len(order), "held": len(longs) + len(shorts), "hedge": abs(exposure),
                     "bitcoin": abs(weights[sl.HEDGE])}


def book(read: lab.Variable, direction: Callable[[date], int], log: list | None = None) -> Callable[..., dict[str, float]]:
    """The book's weigher on ``read``. ``log`` receives ``(day, parts)`` at every decision of a month with ten
    members; ``parts`` is empty for a flat week."""
    def weigher(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        way = direction(day)
        if way == 0 or not members:
            return {}
        kept = sl.without_tail(market, members, day)
        values = {s: v for s in kept if (v := read(market, s, day)) is not None}
        vols = {s: bs.FEATURES["vol"](market, s, day, lab.LOOKBACK) for s in values}
        betas = {s: (1.0 if s == sl.HEDGE else bs.FEATURES["beta"](market, s, day, lab.LOOKBACK)) for s in values}
        weights, parts = book_weights(values, vols, betas, long_high=way > 0)
        if log is not None:
            log.append((day, parts))
        return weights
    return weigher


def standing(market: xsb.Market, monthly: Mapping[date, Sequence[str]], read: lab.Variable,
             span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """How often the book stands, by year, with the counts of ranked and of held names in the weeks it does.
    Weights only: no return of any book is computed."""
    log: list = []
    weigher = book(read, lambda _day: 1, log)
    for day in xsb.held_days(span[0], span[1] - timedelta(days=1)):
        if sl.is_decision(bs.CADENCE, day, 1):
            weigher(market, monthly.get(date(day.year, day.month, 1), ()), day, bs.CADENCE)
    years: dict[int, dict[str, Any]] = {}
    for day, parts in log:
        row = years.setdefault(day.year, {"decisions": 0, "stood": 0, "names": {}, "held": {}})
        row["decisions"] += 1
        if parts:
            row["stood"] += 1
            for key in ("names", "held"):
                row[key][str(parts[key])] = row[key].get(str(parts[key]), 0) + 1
    for row in years.values():
        row["share"] = round(row["stood"] / row["decisions"], 4)
    passes = all(y in years and years[y]["stood"] >= STAND_SHARE * years[y]["decisions"] for y in STAND_YEARS)
    return {"years": {str(y): years[y] for y in sorted(years)}, "passes": passes}


# --- one book, measured ---------------------------------------------------------------------------------------------

def annual_volatility(months: Sequence[float]) -> float | None:
    """The monthly nets' standard deviation as a yearly rate on total position (the months ``annual_sharpe`` reads)."""
    return statistics.stdev(months) * math.sqrt(12) / bs.POSITION_TOTAL if len(months) > 1 else None


def one_book(market: xsb.Market, monthly: Mapping[date, Sequence[str]], read: lab.Variable,
             span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """``read`` through the book at its registered size (one a side), by the sweep's rule for the side, held weekly
    at the engine's costs. The monthly nets are kept, so every later fact comes from the file."""
    ics = sl.decision_ics(market, read, monthly, span)
    if len(ics) < lab.MIN_DECISIONS:
        return {"skipped": "ranked at too few decisions"}
    mean = statistics.fmean(ics.values())
    way = 1 if mean > 0 else -1
    log: list = []
    seen: dict[str, Any] = {}

    def held(*args: Any, **kwargs: Any) -> Any:
        seen["sim"] = sl.simulate_held(*args, **kwargs)
        return seen["sim"]

    report = sl.measure(market, book(read, lambda _day: way, log), span, simulate=held, monthly=monthly)
    daily = seen["sim"]["daily"]
    _, months = bs.annual_sharpe(daily, span[0], span[1])
    names = bs._complete_months(span[0], span[1])
    by_year = {year: annual_volatility([v for m, v in zip(names, months) if m.startswith(year)])
               for year in sorted({m[:4] for m in names})}
    stood = [parts for _, parts in log if parts]
    return {"long": "high" if way > 0 else "low", "mean_rank_correlation": round(mean, 4), "decisions_ranked": len(ics),
            "monthly_net": months, "annual_volatility": annual_volatility(months), "volatility_by_year": by_year,
            "annual_sharpe": report["annual_sharpe"], "total_position_annual_pct": report["total_position_annual_pct"],
            "max_drawdown": fb.max_drawdown({day: row["net"] / bs.POSITION_TOTAL for day, row in daily.items()}),
            "cost_pct": report["cost_pct"], "funding_pct": report["funding_pct"],
            "stood_share": round(len(stood) / len(log), 4) if log else None,
            "hedge_mean": statistics.fmean(p["hedge"] for p in stood) if stood else None,
            "hedge_max": max(p["hedge"] for p in stood) if stood else None,
            "bitcoin_mean": statistics.fmean(p["bitcoin"] for p in stood) if stood else None,
            "bitcoin_over_cap_share": round(sum(1 for p in stood if p["bitcoin"] > NAME_CAP) / len(stood), 4) if stood else None}


# --- the null -------------------------------------------------------------------------------------------------------

def null_variables(count: int = NULLS) -> dict[str, lab.Variable]:
    half = count // 2
    out = {f"t10b_week_{k:03d}": lab._control("week", NULL_SEED + k) for k in range(half)}
    out.update({f"t10b_fixed_{k:03d}": lab._control("fixed", NULL_SEED + k) for k in range(count - half)})
    return out


def null_books(market: xsb.Market, monthly: Mapping[date, Sequence[str]], names: Sequence[str] | None = None,
               span: tuple[date, date] = SPAN) -> dict[str, dict[str, Any]]:
    variables = null_variables()
    return {name: one_book(market, monthly, variables[name], span) for name in (names or variables)}


def null_check(market: xsb.Market, monthly: Mapping[date, Sequence[str]], stored: Mapping[str, Mapping[str, Any]],
               span: tuple[date, date] = SPAN) -> list[str]:
    """The first stored null books of each kind built again; the names whose rows differ (empty: the file holds)."""
    names = [f"t10b_{kind}_{k:03d}" for kind in KINDS for k in range(NULL_CHECK)]
    again = null_books(market, monthly, names, span)
    return [name for name in names if again[name] != stored.get(name)]


# --- the reading ----------------------------------------------------------------------------------------------------

def held_share(sigma: float) -> float:
    """The share of the registered size the book is held at: never above one, cut at the fourth decimal (the
    quotient is rounded at the tenth first, so 0.15 / 0.20 is 0.75 and not a float's 0.7499)."""
    return min(1.0, math.floor(round(TARGET_VOLATILITY / sigma * 10_000, 6)) / 10_000)


def _median(values: Sequence[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return round(statistics.median(kept), 4) if kept else None


def summary(counts: Mapping[str, Any], null: Mapping[str, Any], check: Mapping[str, Any]) -> dict[str, Any]:
    """The doors, and only when every one passes: sigma, the held share, and the facts beside them."""
    books = null.get("books") or {}
    doors = {"universe": counts.get("members_differ") == [] and bool(counts.get("months_with_ten")),
             "stands": bool((counts.get("standing") or {}).get("passes")),
             "complete": len(books) == NULLS and all(b.get("annual_volatility") is not None for b in books.values()),
             "rebuilt": (check.get("differ") == [] and check.get("rebuilt") == 2 * NULL_CHECK
                         and check.get("null_measured_at") is not None
                         and check.get("null_measured_at") == null.get("measured_at"))}
    if not all(doors.values()):
        return {"doors": doors, "doors_pass": False}
    sigma = statistics.median(b["annual_volatility"] for b in books.values())
    share = held_share(sigma)
    sharpes = sorted(b["annual_sharpe"] for b in books.values() if b.get("annual_sharpe") is not None)
    by_kind: dict[str, Any] = {}
    for kind in KINDS:
        half = [b for name, b in books.items() if name.startswith(f"t10b_{kind}_")]
        by_kind[kind] = {
            "books": len(half), "annual_volatility": _median([b["annual_volatility"] for b in half]),
            "cost_pct": _median([b["cost_pct"] for b in half]), "max_drawdown": _median([b["max_drawdown"] for b in half]),
            "past_drawdown_line": sum(1 for b in half if b["max_drawdown"] <= DRAWDOWN_LINE),
            "past_drawdown_line_at_held_share": sum(1 for b in half if b["max_drawdown"] * share <= DRAWDOWN_LINE)}
    years = sorted({y for b in books.values() for y in b["volatility_by_year"]})
    facts = {
        "by_kind": by_kind,
        "volatility_by_year": {y: _median([b["volatility_by_year"].get(y) for b in books.values()]) for y in years},
        "sharpe": {"mean": round(statistics.fmean(sharpes), 4), "max": sharpes[-1],
                   "p95": sharpes[min(len(sharpes) - 1, math.ceil(0.95 * len(sharpes)) - 1)]},
        "max_drawdown": _median([b["max_drawdown"] for b in books.values()]),
        "past_drawdown_line": sum(1 for b in books.values() if b["max_drawdown"] <= DRAWDOWN_LINE),
        "past_drawdown_line_at_held_share": sum(1 for b in books.values() if b["max_drawdown"] * share <= DRAWDOWN_LINE),
        "stood_share": _median([b.get("stood_share") for b in books.values()]),
        "hedge_mean": _median([b.get("hedge_mean") for b in books.values()]),
        "hedge_max": _median([b.get("hedge_max") for b in books.values()]),
        "bitcoin_mean": _median([b.get("bitcoin_mean") for b in books.values()]),
        "bitcoin_over_cap_share": _median([b.get("bitcoin_over_cap_share") for b in books.values()])}
    return {"doors": doors, "doors_pass": True, "books": len(books), "sigma": sigma, "held_share": share,
            "target_volatility": TARGET_VOLATILITY, "facts": facts}


# --- commands -------------------------------------------------------------------------------------------------------

def _load(path: Path | None) -> Any:
    return None if path is None else json.loads(path.read_text(encoding="utf-8"))


def _emit(body: Mapping[str, Any], command: str, market: xsb.Market | None = None) -> None:
    head: dict[str, Any] = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": command,
                            "span": [d.isoformat() for d in SPAN], "reads": "random variables only"}
    if market is not None:
        head.update({**xsb.provenance(), "last_day_read": lab.last_day(market).isoformat()})
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_book", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("counts", "null", "check", "summary"))
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    parser.add_argument("--members", type=Path, default=None, help="counts: the recorded members-top10.json")
    parser.add_argument("--counts", type=Path, default=None, help="null, summary: the counts output")
    parser.add_argument("--null", type=Path, default=None, help="check, summary: the null file")
    parser.add_argument("--check", type=Path, default=None, help="summary: the check output")
    args = parser.parse_args(argv)
    needs = {"counts": ("members",), "null": ("counts",), "check": ("null",), "summary": ("counts", "null", "check")}
    missing = [f"--{name}" for name in needs[args.command] if getattr(args, name) is None]
    if missing:
        print(f"refused: {args.command} needs {', '.join(missing)}", file=sys.stderr)
        return EXIT_USAGE
    try:
        given = {name: _load(getattr(args, name)) for name in needs[args.command]}
    except (OSError, ValueError) as error:
        print(f"refused: cannot read an input file: {error}", file=sys.stderr)
        return EXIT_USAGE
    if args.command == "summary":
        body = summary(given["counts"], given["null"], given["check"])
        _emit(body, args.command)
        return EXIT_OK if body["doors_pass"] else EXIT_BLOCKED
    if not xsb._in_sandbox():
        print("refused: runs in the research sandbox only (scripts/research/sandbox_run.sh)", file=sys.stderr)
        return EXIT_USAGE
    if args.command == "null" and not (given["counts"].get("members_differ") == []
                                       and (given["counts"].get("standing") or {}).get("passes")):
        print("refused: the counts did not pass (the members differ, or the book does not stand)", file=sys.stderr)
        return EXIT_USAGE
    if args.command == "check" and len(given["null"].get("books") or {}) != NULLS:
        print(f"refused: --null is not this measurement's {NULLS} null books", file=sys.stderr)
        return EXIT_USAGE
    cache = args.cache or Path(os.environ.get("RESEARCH_CACHE", str(Path.home() / "research" / "cache")))
    market = lab.hold(cache, attach=False)
    if market is None:
        print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
        return EXIT_BLOCKED
    if lab.last_day(market) > SPAN[1]:
        print("refused: the market reaches past the search span", file=sys.stderr)
        return EXIT_USAGE
    monthly = td.monthly_top10(market)
    if args.command == "counts":
        differ = td.members_differ(monthly, given["members"].get("top10") or {})
        body: dict[str, Any] = {"members_differ": differ, "months_with_ten": sum(1 for m in monthly.values() if m)}
        if not differ:
            body["standing"] = standing(market, monthly, null_variables()["t10b_fixed_000"])
        _emit(body, args.command, market)
        return EXIT_OK if not differ and body["standing"]["passes"] else EXIT_BLOCKED
    if args.command == "null":
        _emit({"books": null_books(market, monthly)}, args.command, market)
        return EXIT_OK
    differ = null_check(market, monthly, given["null"]["books"])
    _emit({"differ": differ, "rebuilt": 2 * NULL_CHECK, "null_measured_at": given["null"].get("measured_at")},
          args.command, market)
    return EXIT_BLOCKED if differ else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
