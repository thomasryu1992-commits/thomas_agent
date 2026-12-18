"""The top-10 book's ladder for one registered design, and the description sheet printed beside it.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` sections 226 (the frame), 156 (the drawdown), 225 (the held
share), 229 (the sheet) and 248 (the registration that built this). Nothing here simulates: every function reads the
daily rows a design's one measurement produced, and the recorded null file.

- **The size:** yearly returns, each year's return and the drawdown are judged at :data:`HELD_SHARE` of the
  registered size (one a side). The rows are scaled first and the recorded rules are then applied unchanged
  (``basket_search.clears_entry``, ``strategy_ladder.later_years`` / ``beside_nulls`` / ``stability``). The annual
  Sharpe does not depend on the size and is read on the rows as measured.
- **The drawdown** (section 156.2) is part of the entry rung for a design on this book only. The shared entry rule
  is not changed: every recorded book is still read as it was.
- **The null** is the recorded file's :data:`NULL_BOOKS` books fixed per coin (section 226.2 (2)). The file is
  matched by its sha256 and never rebuilt here.
- **The sheet** (section 229) describes and judges nothing: no value in it passes or fails a design.
- **Never:** :data:`HELD_SHARE` computed from a file or a return; another null; a sheet row added after a result.
"""

from __future__ import annotations

import hashlib
import json
import statistics
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.research import basket_search as bs  # noqa: E402
from scripts.research import cross_section_basket as xsb  # noqa: E402
from scripts.research import funding_basis as fb  # noqa: E402
from scripts.research import strategy_ladder as sl  # noqa: E402
from scripts.research import top10_book as tb  # noqa: E402
from scripts.research import top10_door as td  # noqa: E402

SPEC = "TOP10_LADDER_V0.1"
SPAN = sl.SPAN
HELD_SHARE = 0.6052                        # section 225.2: frozen there, never recomputed
NULL_SHA256 = "dc5c314a375530007b1b9286e00df70af62c216426168ef1e3090e8d86b9ec1f"   # top10book/null.json (section 225)
NULL_KIND = "fixed"                        # the half drawn once per coin (section 226.2 (2))
NULL_BOOKS = 300
LEG_TOLERANCE = 1e-9                       # the legs against the book's net, day by day (section 229.2 (3))
PARTS = ("gross", "cost", "funding", "net")
SIDES = ("long", "short", "bitcoin")       # the alts bought, the alts sold, Bitcoin's whole position
SOURCES = {"price": "gross", "funding": "funding", "cost": "cost", "net": "net"}

Rows = Mapping[date, Mapping[str, Any]]


# --- the size and the rungs -----------------------------------------------------------------------------------------

def scaled(daily: Rows, share: float = HELD_SHARE) -> dict[date, dict[str, Any]]:
    """The same rows at ``share`` of the registered size: every part, and the legs when there are any."""
    out: dict[date, dict[str, Any]] = {}
    for day, row in daily.items():
        out[day] = {part: row[part] * share for part in PARTS}
        if "legs" in row:
            out[day]["legs"] = {leg: value * share for leg, value in row["legs"].items()}
    return out


def report(daily: Rows, span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """``strategy_ladder.measure``'s report from daily rows already simulated, and the drawdown of section 156.2
    (the daily net on total position, added, against the highest level so far)."""
    sharpe, values = bs.annual_sharpe(daily, *span)
    out: dict[str, Any] = {"annual_sharpe": sharpe, "sum_pct": round(sum(values) * 100, 2), "months": len(values)}
    out["total_position_annual_pct"] = bs.total_position_annual_pct(out["sum_pct"], out["months"])
    out["clears_entry"] = bs.clears_entry(out)
    out["years_total_position_pct"] = {
        str(y): round(sum(r["net"] for d, r in daily.items() if d.year == y) * 100 / bs.POSITION_TOTAL, 2)
        for y in sorted({d.year for d in daily})}
    out["cost_pct"] = round(sum(r.get("cost", 0.0) for r in daily.values()) * 100, 2)
    out["funding_pct"] = round(sum(r.get("funding", 0.0) for r in daily.values()) * 100, 2)
    out["stability"] = sl.stability(out["years_total_position_pct"])
    out["max_drawdown"] = fb.max_drawdown({day: row["net"] / bs.POSITION_TOTAL for day, row in daily.items()})
    return out


def verdict(daily: Rows, null_sharpes: Sequence[float], span: tuple[date, date] = SPAN,
            *, candidates: int = 1, share: float = HELD_SHARE) -> dict[str, Any]:
    """The four rungs of section 226.1 for one design's rows: 2(a) the entry rule with the drawdown, 2(b) the later
    three years, 2(c) beside the fixed null books, 3 the year-by-year stability. ``share`` is :data:`HELD_SHARE`
    for every design on this book; the tests move it to put a row exactly on a line."""
    registered, held = report(daily, span), report(scaled(daily, share), span)
    sharpe = registered["annual_sharpe"]
    entry = {"annual_sharpe": sharpe, "total_position_annual_pct": held["total_position_annual_pct"],
             "max_drawdown": round(held["max_drawdown"], 6),
             "sharpe_and_return": bs.clears_entry({**held, "annual_sharpe": sharpe}),
             "within_drawdown": td.within_drawdown(held)}
    entry["passes"] = entry["sharpe_and_return"] and entry["within_drawdown"]
    rungs = {"2a_entry": entry, "2b_later_years": sl.later_years(held["years_total_position_pct"]),
             "2c_beside_null": sl.beside_nulls(sharpe, null_sharpes, candidates=candidates),
             "3_stability": sl.stability(held["years_total_position_pct"])}
    missed = [name for name, rung in rungs.items() if not rung["passes"]]
    return {"held_share": share, "rungs": rungs, "missed": missed, "passes": not missed,
            "years_total_position_pct": held["years_total_position_pct"],
            "at_registered_size": {k: registered[k] for k in ("annual_sharpe", "total_position_annual_pct",
                                                                "years_total_position_pct", "cost_pct", "funding_pct")}}


# --- the recorded null ----------------------------------------------------------------------------------------------

def read_null(path: Path) -> dict[str, dict[str, Any]]:
    """The recorded null file's books fixed per coin. Raises ``ValueError`` unless the file is the recorded one."""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != NULL_SHA256:
        raise ValueError("not the recorded null file (its sha256 differs)")
    books = json.loads(raw).get("books") or {}
    fixed = {name: book for name, book in books.items() if name.startswith(f"t10b_{NULL_KIND}_")}
    if len(fixed) != NULL_BOOKS or any(book.get("annual_sharpe") is None for book in fixed.values()):
        raise ValueError(f"the null file does not hold {NULL_BOOKS} measured books fixed per coin")
    return fixed


def null_sharpes(fixed: Mapping[str, Mapping[str, Any]]) -> list[float]:
    return [book["annual_sharpe"] for book in fixed.values()]


# --- the sheet (section 229) ----------------------------------------------------------------------------------------

def leg_name(side: str, symbol: str) -> str:
    return f"{side}|{symbol}"


def legs_hold(daily: Rows, legs_daily: Rows) -> dict[str, Any]:
    """Section 229.2 (3): the run split by leg has the verdict run's own net every day, and its legs add up to it."""
    if set(daily) != set(legs_daily):
        return {"holds": False, "why": "the two runs do not have the same days"}
    net_gap = max((abs(legs_daily[day]["net"] - row["net"]) for day, row in daily.items()), default=0.0)
    leg_gap = max((abs(sum(row.get("legs", {}).values()) - row["net"]) for row in legs_daily.values()), default=0.0)
    if net_gap > LEG_TOLERANCE:
        return {"holds": False, "why": "the split run's net is not the verdict run's", "largest_gap": net_gap}
    if leg_gap > LEG_TOLERANCE:
        return {"holds": False, "why": "the legs do not sum to the book's net", "largest_gap": leg_gap}
    return {"holds": True, "largest_gap": max(net_gap, leg_gap)}


def _pct(value: float) -> float:
    return value * 100 / bs.POSITION_TOTAL


def _weeks(daily: Rows) -> list[float]:
    """The net of each held week: from a trade day (the day after a decision) to the day before the next."""
    weeks: list[float] = []
    for day in sorted(daily):
        if not weeks or sl.is_decision(bs.CADENCE, day - timedelta(days=1), 1):
            weeks.append(0.0)
        weeks[-1] += daily[day]["net"]
    return weeks


def drawdown_path(daily: Rows) -> dict[str, Any]:
    """Section 156.2's series with its dates: the peak the deepest fall is measured from (None when that is the
    starting level), the trough, the first later day back at that peak, and the longest run of days under a peak."""
    level = peak = worst = 0.0
    peak_day = recovered = None
    found: tuple[float, date | None, date] | None = None          # the deepest fall: its peak level, peak day, trough
    under = longest = 0
    for day in sorted(daily):
        level += daily[day]["net"] / bs.POSITION_TOTAL
        if level >= peak:
            peak, peak_day, under = level, day, 0
        else:
            under += 1
            longest = max(longest, under)
            if level - peak < worst:
                worst, found, recovered = level - peak, (peak, peak_day, day), None
        if found is not None and recovered is None and day > found[2] and level >= found[0]:
            recovered = day
    return {"max_drawdown": round(worst, 6), "peak": found[1].isoformat() if found and found[1] else None,
            "trough": found[2].isoformat() if found else None,
            "recovered": recovered.isoformat() if recovered else None, "longest_days_under_a_peak": longest}


def sheet(daily: Rows, legs_daily: Rows, log: Sequence[tuple[date, Mapping[str, Any]]],
          fixed: Mapping[str, Mapping[str, Any]], span: tuple[date, date] = SPAN,
          *, share: float = HELD_SHARE) -> dict[str, Any]:
    """The seven rows of section 229.3 and the four values of 229.4, or a refusal when the split run is not the
    verdict run. Percentages are on total position at :data:`HELD_SHARE`; ratios and counts do not depend on size;
    the four values beside the null are in the null file's own units (the registered size)."""
    check = legs_hold(daily, legs_daily)
    if not check["holds"]:
        return {"refused": check["why"], "largest_gap": check.get("largest_gap")}
    held, held_legs = scaled(daily, share), scaled(legs_daily, share)
    months = bs._complete_months(*span)
    span_years = len(months) / 12
    years = sorted({d.year for d in daily})
    _, monthly = bs.annual_sharpe(held, *span)
    split = sl.book_legs(held, span)

    def year_sum(rows: Rows, read: Any, year: int) -> float:
        return round(_pct(sum(read(row) for day, row in rows.items() if day.year == year)), 2)

    sources = {"annual_pct": split["annual_pct"], "sharpe_terms": split["sharpe_terms"],
               "by_year_pct": {str(y): {name: year_sum(held, lambda row, part=part: row[part], y)
                                        for name, part in SOURCES.items()} for y in years}}

    def side_of(leg: str) -> str:
        return leg.split("|", 1)[0]

    sides = {}
    for side in SIDES:
        read = lambda row, side=side: sum(v for leg, v in row["legs"].items() if side_of(leg) == side)   # noqa: E731
        total = sum(read(row) for row in held_legs.values())
        sides[side] = {"annual_pct": round(_pct(total) / span_years, 4) if span_years else None,
                       "by_year_pct": {str(y): year_sum(held_legs, read, y) for y in years}}

    by_year = {str(y): {"net_pct": year_sum(held, lambda row: row["net"], y),
                        "annual_volatility": tb.annual_volatility([v for m, v in zip(months, monthly) if m.startswith(str(y))])}
               for y in years}

    coins: dict[str, float] = {}
    for row in held_legs.values():
        for leg, value in row["legs"].items():
            symbol = leg.split("|", 1)[1]
            coins[symbol] = coins.get(symbol, 0.0) + value
    alts = sorted(((round(_pct(v), 2), s) for s, v in coins.items() if s != sl.HEDGE), reverse=True)
    names = {"held_ever": len(coins), "bitcoin_pct": round(_pct(coins[sl.HEDGE]), 2) if sl.HEDGE in coins else None,
             "largest": [[s, v] for v, s in alts[:3]], "smallest": [[s, v] for v, s in alts[-3:][::-1]]}

    unit = (xsb.cost.DEFAULT_TAKER_FEE_BPS + xsb.cost.DEFAULT_SLIPPAGE_BPS) / 10_000
    traded = {day: row["cost"] / unit for day, row in daily.items()}
    at_decisions = [v / bs.POSITION_TOTAL for day, v in traded.items() if sl.is_decision(bs.CADENCE, day - timedelta(days=1), 1)]
    turnover = {"annual_times": round(sum(traded.values()) / bs.POSITION_TOTAL / span_years, 4) if span_years else None,
                "weekly_median_times": round(statistics.median(at_decisions), 4) if at_decisions else None,
                "cost_annual_pct": split["annual_pct"]["cost"]}

    weeks = _weeks(held)
    worst = {"worst_week_pct": round(_pct(min(weeks)), 2) if weeks else None,
             "worst_month_pct": round(_pct(min(monthly)), 2) if monthly else None, **drawdown_path(held)}

    stood = [parts for _, parts in log if parts]

    def spread(key: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for parts in stood:
            out[str(parts[key])] = out.get(str(parts[key]), 0) + 1
        return dict(sorted(out.items(), key=lambda item: int(item[0])))

    seat = {"stood_share": round(len(stood) / len(log), 4) if log else None, "names": spread("names") if stood else {},
            "held": spread("held") if stood else {},
            "hedge_mean": statistics.fmean(p["hedge"] for p in stood) if stood else None,
            "hedge_max": max(p["hedge"] for p in stood) if stood else None,
            "bitcoin_mean": statistics.fmean(p["bitcoin"] for p in stood) if stood else None,
            "bitcoin_over_cap_share": round(sum(1 for p in stood if p["bitcoin"] > tb.NAME_CAP) / len(stood), 4) if stood else None}

    registered = report(daily, span)
    _, raw_months = bs.annual_sharpe(daily, *span)
    ours = {"cost_pct": registered["cost_pct"], "funding_pct": registered["funding_pct"],
            "max_drawdown": registered["max_drawdown"], "worst_month": min(raw_months) if raw_months else None}
    theirs = {"cost_pct": statistics.median(b["cost_pct"] for b in fixed.values()),
              "funding_pct": statistics.median(b["funding_pct"] for b in fixed.values()),
              "max_drawdown": statistics.median(b["max_drawdown"] for b in fixed.values()),
              "worst_month": statistics.median(min(b["monthly_net"]) for b in fixed.values())}
    return {"held_share": share, "largest_gap": check["largest_gap"],
            "1_sources": sources, "2_sides": sides, "3_years": by_year, "4_coins": names, "5_turnover": turnover,
            "6_bad_stretches": worst, "7_seat": seat,
            "beside_null_median": {"design": ours, "null_median": theirs, "units": "the null file's: registered size"}}
