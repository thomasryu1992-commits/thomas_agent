"""The entrant book on the top ten: its one return read, both sides, beside fake-entrant books.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` sections 301.5 (the three defaults), 303 (the doors passed) and
304 (this registration). Thomas: "예" (2026-12-09) to reading the return once with the defaults.

- **The book** is ``top10_entrant_doors.week`` unchanged, with the Bitcoin offset: entrants against stayers, one a
  side. The **buy** side holds the entrants long; the **sell** side is the same weights with every sign turned.
  Each side is simulated on its own through the engine the recorded top-10 books went through
  (``strategy_ladder.measure`` on ``simulate_held``, weekly, the recorded members).
- **Two candidates this round** (:data:`CANDIDATES`): the null rung's line is 0.05 / 2. The side is never chosen
  from the data; both are judged and reported.
- **The control** (section 301.5): :data:`NULL_BOOKS` fake-entrant books per side. Book k draws, in every month that
  has an entry, as many names from the month's ten as the month really took in, with a seed of its own
  (:func:`fake_entries`), and goes through the same book and engine. The buy side is judged beside the books that
  buy the fake entrants, the sell side beside the books that sell them (the same draws, signs turned).
- **The size** is ``top10_ladder.HELD_SHARE`` (0.6052) unchanged, and the rungs are ``top10_ladder.verdict``.
- **The form's line 4** (section 301.6) is the ladder alone: a side that misses a rung is dropped. The price leg's
  annual percent is printed beside it and judges nothing.
- **A run that could not read its inputs is not a result.** A fake book without an annual Sharpe, or a side whose
  weekly log does not stand in the weeks the doors counted (:func:`same_weeks`), stops the command with nothing
  printed. The log's ``hedge`` is the doors' absolute exposure, the same for both sides.
- **Never:** a third side, another control, size, span or line after the read; a second read.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
from datetime import date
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
from scripts.research import top10_door as td  # noqa: E402
from scripts.research import top10_entrant_doors as ed  # noqa: E402
from scripts.research import top10_ladder as lad  # noqa: E402
from scripts.research import top10_pair as tp  # noqa: E402

SPEC = "TOP10_ENTRANT_MEASURE_V0.1"
SPAN = sl.SPAN
SIDES = {"buy": 1, "sell": -1}             # the sign the entrant book's weights are held at
CANDIDATES = 2                             # both sides go up this round (section 301.5)
NULL_BOOKS = 300                           # fake-entrant books per side (section 301.5)
NULL_SEED = "top10-entrant-null-304"       # this read's own seed; book k draws with f"{NULL_SEED}-{k}"

Entry = Mapping[date, frozenset]


def fake_entries(monthly: Mapping[date, Sequence[str]], k: int) -> dict[date, frozenset[str]]:
    """Fake book ``k``: in every month that has an entry, as many names drawn from the month's ten as the month
    really took in. The draw depends on ``k`` and the month list only."""
    rng = random.Random(f"{NULL_SEED}-{k}")
    return {month: frozenset(rng.sample(sorted(monthly[month]), len(names)))
            for month, names in sorted(ed.month_entrants(monthly).items())}


def weigher_for(entry: Entry, sign: int, log: list | None = None,
                targets: dict | None = None) -> Callable[..., dict[str, float]]:
    """The engine's weigher for the entrant book on ``entry`` at ``sign``. ``log`` receives ``(day, parts)`` with
    the keys the sheet reads; ``targets`` the weights of each decision."""
    def weigher(market: xsb.Market, members: Sequence[str], day: date, signal: str,
                *, seed: str | None = None) -> dict[str, float]:
        if not members:
            return {}
        weights, parts = ed.week(market, members, day, entry.get(ed._month(day)), offset=True)
        weights = {s: sign * w for s, w in weights.items()}
        if parts:
            parts = {**parts, "held": parts["entrants"] + parts["stayers"], "bitcoin": abs(weights.get(sl.HEDGE, 0.0))}
        if log is not None:
            log.append((day, parts))
        if targets is not None:
            targets[day] = weights
        return weights
    return weigher


def _daily(market: xsb.Market, monthly: Mapping[date, Sequence[str]], weigher: Callable[..., dict[str, float]],
           span: tuple[date, date]) -> tuple[dict[str, Any], Mapping[date, Mapping[str, Any]]]:
    seen: dict[str, Any] = {}

    def held(*args: Any, **kwargs: Any) -> Any:
        seen["sim"] = sl.simulate_held(*args, **kwargs)
        return seen["sim"]

    report = sl.measure(market, weigher, span, simulate=held, monthly=monthly)
    return report, seen["sim"]["daily"]


def same_weeks(log: Sequence[tuple[date, Mapping[str, Any]]], standing: Mapping[str, Any]) -> bool:
    """The read stands in the weeks the doors counted (section 303), with the same entrants a week, year by year."""
    years: dict[str, dict[str, Any]] = {}
    for day, parts in log:
        row = years.setdefault(str(day.year), {"decisions": 0, "stood": 0, "entrants": {}})
        row["decisions"] += 1
        if parts:
            row["stood"] += 1
            row["entrants"][str(parts["entrants"])] = row["entrants"].get(str(parts["entrants"]), 0) + 1
    theirs = {y: {k: row[k] for k in ("decisions", "stood", "entrants")} for y, row in standing["years"].items()}
    return years == theirs


def null_record(daily: Mapping[date, Mapping[str, Any]], span: tuple[date, date]) -> dict[str, Any]:
    """What the ladder and the sheet read of a fake book: its Sharpe and the four values the sheet sets beside."""
    rep = lad.report(daily, span)
    _, months = bs.annual_sharpe(daily, *span)
    return {"annual_sharpe": rep["annual_sharpe"], "cost_pct": rep["cost_pct"], "funding_pct": rep["funding_pct"],
            "max_drawdown": rep["max_drawdown"], "monthly_net": months}


def null_books(market: xsb.Market, monthly: Mapping[date, Sequence[str]], sign: int,
               span: tuple[date, date] = SPAN, count: int | None = None) -> dict[str, dict[str, Any]]:
    """The side's fake-entrant books. Raises ``ValueError`` when a book has no annual Sharpe."""
    books: dict[str, dict[str, Any]] = {}
    for k in range(NULL_BOOKS if count is None else count):
        _, daily = _daily(market, monthly, weigher_for(fake_entries(monthly, k), sign), span)
        books[f"fake_{k:03d}"] = record = null_record(daily, span)
        if record["annual_sharpe"] is None:
            raise ValueError(f"fake book {k} has no annual Sharpe")
    return books


def simulated(market: xsb.Market, monthly: Mapping[date, Sequence[str]], entry: Entry, sign: int,
              span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The side through the engine, then once more split by leg for the sheet (``top10_pair.simulated``'s way)."""
    log: list = []
    targets: dict[date, dict[str, float]] = {}
    weigher = weigher_for(entry, sign, log, targets)
    report, daily = _daily(market, monthly, weigher, span)
    again = lad.report(daily, span)
    if any(report[key] != again[key] for key in report):
        raise ValueError("the ladder module does not read the rows as strategy_ladder.measure does")
    first_log = list(log)
    log.clear()

    def leg_of(symbol: str, decision: date) -> str:
        if symbol == sl.HEDGE:
            return lad.leg_name("bitcoin", symbol)
        return lad.leg_name("long" if targets.get(decision, {}).get(symbol, 0.0) > 0 else "short", symbol)

    try:
        split, failed = sl.simulate_held(market, bs.CADENCE, monthly, start=span[0], end=span[1], weigher=weigher,
                                         leg_of=leg_of)["daily"], None
    except Exception as error:      # the verdict's rows are already in hand
        split, failed = {}, f"{type(error).__name__}: {error}"
    return {"daily": daily, "log": first_log, "legs_daily": split, "split_failed": failed}


def ledger_line(daily: Mapping[date, Mapping[str, Any]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Section 276's row from this run alone: the mean monthly net and its standard error, on total position at the
    held share, in percent a month. Judges nothing."""
    _, months = bs.annual_sharpe(lad.scaled(daily), *span)
    pct = [lad._pct(v) for v in months]
    if len(pct) < 2:
        return {"months": len(pct), "mean_monthly_pct": None, "standard_error_pct": None}
    return {"months": len(pct), "mean_monthly_pct": round(statistics.fmean(pct), 4),
            "standard_error_pct": round(statistics.stdev(pct) / len(pct) ** 0.5, 4)}


def measure_side(market: xsb.Market, monthly: Mapping[date, Sequence[str]], side: str,
                 nulls: Mapping[str, Mapping[str, Any]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """One side: the four rungs beside its own fake books, line 4's sign, then the sheet (which judges nothing)."""
    run = simulated(market, monthly, ed.month_entrants(monthly), SIDES[side], span)
    ladder = lad.verdict(run["daily"], [b["annual_sharpe"] for b in nulls.values()], span, candidates=CANDIDATES)
    body: dict[str, Any] = {"outcome": "PASS" if ladder["passes"] else "CLOSED", "ladder": ladder,
                            "closed_by": ladder["missed"],
                            "price_leg_described": tp.price_carries(run["daily"], span)["price_annual_pct"],
                            "null_sharpe_median": round(statistics.median(b["annual_sharpe"] for b in nulls.values()), 4)}
    body["ledger"] = ledger_line(run["daily"], span)
    try:
        body["sheet"] = lad.sheet(run["daily"], run["legs_daily"], run["log"], nulls, span)
    except Exception as error:      # the sheet describes; it never takes the verdict down with it
        body["sheet"] = {"refused": f"the sheet could not be built: {type(error).__name__}: {error}"}
    if run["split_failed"]:
        body["sheet"]["split_failed"] = run["split_failed"]
    body["rows"] = {"daily": tp._rows(run["daily"]), "legs_daily": tp._rows(run["legs_daily"]), "log": [[day.isoformat(), parts] for day, parts in run["log"]]}
    return body


def measure(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN,
            *, count: int | None = None) -> dict[str, Any]:
    """The registered read: each side beside its own fake books. The round passes when a side passes."""
    sides: dict[str, Any] = {}
    nulls: dict[str, Any] = {}
    for side, sign in SIDES.items():
        nulls[side] = null_books(market, monthly, sign, span, count)
        sides[side] = measure_side(market, monthly, side, nulls[side], span)
    for side in SIDES:
        log = [(date.fromisoformat(day), parts) for day, parts in sides[side]["rows"]["log"]]
        if not same_weeks(log, ed.standing(market, monthly, span)):
            raise ValueError(f"the {side} side does not stand in the weeks the doors counted")
    passed = [side for side in SIDES if sides[side]["outcome"] == "PASS"]
    return {"outcome": "PASS" if passed else "CLOSED", "passed_sides": passed, "sides": sides,
            "candidates_this_round": CANDIDATES, "null_books_per_side": len(nulls["buy"]), "null_seed": NULL_SEED,
            "held_share": lad.HELD_SHARE, "nulls": nulls, "reads_returns": True}


def _emit(body: Mapping[str, Any], market: xsb.Market) -> None:
    head = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": "measure",
            "span": [d.isoformat() for d in SPAN],
            "reads": "the entrant book's return on the search span, once, both sides, beside fake-entrant books",
            **xsb.provenance(), "last_day_read": lab.last_day(market).isoformat()}
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_entrant_measure", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("measure",))
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    parser.add_argument("--members", type=Path, default=None, help="the recorded members-top10.json")
    args = parser.parse_args(argv)
    if args.members is None:
        print("refused: measure needs --members", file=sys.stderr)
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
    market = lab.hold(cache, attach=False, flow=True)              # the doors' load (section 302.2)
    if market is None:
        print("BLOCKED: contract types are missing from the cache", file=sys.stderr)
        return EXIT_BLOCKED
    if lab.last_day(market) > SPAN[1]:
        print("refused: the market reaches past the search span", file=sys.stderr)
        return EXIT_USAGE
    monthly = td.monthly_top10(market)
    differ = td.members_differ(monthly, recorded.get("top10") or {})
    if differ:
        print(f"BLOCKED: the universe is not the recorded one in {len(differ)} month(s); nothing is read", file=sys.stderr)
        return EXIT_BLOCKED
    try:
        body = measure(market, monthly)
    except ValueError as error:
        print(f"BLOCKED: {error}; nothing is printed", file=sys.stderr)
        return EXIT_BLOCKED
    _emit(body, market)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
