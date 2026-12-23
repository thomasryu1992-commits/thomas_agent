"""Multi-asset trend: one past reading of the first bundle leg, on long futures history.

``docs/proposals/STRATEGY_BUNDLE_V0.1.md`` §5 and §9 (Thomas 2026-12-23: "기본값대로"). Sixteen of the seventeen
non-equity Hyperliquid ``xyz`` underlyings have a futures series in the public pysystemtrade repository; this reads
those files once, long or short by the sign of each market's own trailing twelve months.

- **One reading.** No second lookback, sizing or basket is tried, and the family closes when the rule is not met.
  ``plan`` reads dates, counts and file hashes only and never computes a return of the book. ``run`` refuses outside
  the research sandbox and refuses when the files are not the registered ones or the window is not the registered one.
- **Return of a market-day:** change of the back-adjusted price over the previous day's *traded* price. The files are
  stitched by differences (panama), so the adjusted level itself reaches zero and below and is never a denominator.
- **Timing:** weights are set on the last trading day of a month, traded at the next day's close, and earn from the
  day after that. Between two decisions a position is held at its size, and the trade that brings it back to that
  size after each day's move is charged like any other.
- **Rule** (:func:`verdict`): mean monthly net return above zero at a one-sided 0.05, and above zero since 2010.
- **Shown, never judged:** the always-long book at the same sizing, and twenty books whose signs are fixed at random.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import statistics
import sys
from bisect import bisect_right
from dataclasses import dataclass, field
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
from scripts.research import funding_basis as fb  # noqa: E402

SPEC = "STRATEGY_BUNDLE_V0.1"
SOURCE_REPO = "pst-group/pysystemtrade"
SOURCE_SHA = "bbf5cf823e16be1cca27493a94099eb8cf33f6e7"
FILES_SHA256 = "d4a0ec52e291666d228d593631bb91a7a4451349e3f3c8a610e48f21c93383b6"  # files_digest()

# xyz symbol -> the file's instrument name. NIFTY has no file and is out by name.
MARKETS = {"BRENTOIL": "BRENT_W", "CL": "CRUDE_W", "NATGAS": "GAS_US", "COPPER": "COPPER", "HO": "HEATOIL",
           "GOLD": "GOLD", "SILVER": "SILVER", "PLATINUM": "PLAT", "PALLADIUM": "PALLAD",
           "EUR": "EUR", "GBP": "GBP", "JPY": "JPY",
           "SP500": "SP500", "XYZ100": "NASDAQ", "JP225": "NIKKEI", "KR200": "KOSPI"}
NO_FUNDING = frozenset({"EUR", "GBP", "JPY"})            # the venue's fixed interest input is zero for these
START, END = date(1983, 10, 1), date(2024, 3, 31)        # first month with MIN_MARKETS markets .. last full month
RECENT_FROM = date(2010, 1, 1)
LOOKBACK = 252                                           # a market's own trading days
VOL_DAYS = 30
STALE_DAYS = 7
MIN_MARKETS = 8
CAP = 0.40
COST = 0.0012                                            # per unit traded: 9 bps fee + 3 bps assumed half-spread
FUNDING_ANNUAL = 0.5 * 0.0001 * 3 * 365                  # a long pays this; a short is credited nothing
MAX_DAY_MOVE = 0.50                                      # beyond this a row is a data fault, not a price
ALPHA_ONE_SIDED = 0.05
RANDOM_BOOKS = 20


class DataFault(Exception):
    """The input is not what was registered; nothing is computed."""


@dataclass
class Series:
    """One market's weekday closes: the back-adjusted price, the traded price and the daily return."""

    days: list[date]
    adjusted: list[float]
    raw: list[float]
    returns: list[float] = field(init=False)             # returns[0] is 0.0: no previous day
    by_day: dict[date, float] = field(init=False)

    def __post_init__(self) -> None:
        if any(v <= 0 for v in self.raw):
            raise DataFault("a traded price is not positive")
        self.returns = [0.0] + [(b - a) / p for a, b, p in zip(self.adjusted, self.adjusted[1:], self.raw)]
        self.by_day = dict(zip(self.days, self.returns))

    def position(self, day: date) -> int:
        """Index of the last close on or before ``day`` (-1 when there is none)."""
        return bisect_right(self.days, day) - 1


def source_dir(cache: Path) -> Path:
    return cache / "pst-futures" / SOURCE_SHA


def files_digest(root: Path) -> str:
    lines = [f"{kind}/{name}.csv {hashlib.sha256((root / kind / f'{name}.csv').read_bytes()).hexdigest()}"
             for kind in ("adjusted", "multiple") for name in sorted(MARKETS.values())]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _rows(path: Path, column: str) -> dict[str, float]:
    with path.open(encoding="utf-8", newline="") as handle:
        return {row["DATETIME"]: float(row[column]) for row in csv.DictReader(handle)
                if row[column].strip() not in ("", "nan")}


def read_series(root: Path, name: str) -> Series:
    """Weekday closes: the day's last row that carries both prices. Saturday and Sunday rows are not read, so a
    Sunday-evening move lands in Monday's return."""
    adjusted, raw = _rows(root / "adjusted" / f"{name}.csv", "price"), _rows(root / "multiple" / f"{name}.csv", "PRICE")
    last: dict[date, str] = {}
    for stamp in sorted(set(adjusted) & set(raw)):
        day = date.fromisoformat(stamp[:10])
        if day.weekday() < 5:
            last[day] = stamp
    days = sorted(last)
    return Series(days, [adjusted[last[d]] for d in days], [raw[last[d]] for d in days])


def load(root: Path) -> dict[str, Series]:
    return {symbol: read_series(root, name) for symbol, name in MARKETS.items()}


def calendar(markets: Mapping[str, Series]) -> list[date]:
    return sorted({d for s in markets.values() for d in s.days})


def month_ends(days: Sequence[date]) -> list[date]:
    """The last trading day of every month that a later month follows."""
    return [a for a, b in zip(days, days[1:]) if (a.year, a.month) != (b.year, b.month)]


def eligible(series: Series, day: date) -> bool:
    i = series.position(day)
    return i >= LOOKBACK and (day - series.days[i]).days <= STALE_DAYS and series_vol(series, i) > 0


def series_vol(series: Series, i: int) -> float:
    return statistics.stdev(series.returns[i - VOL_DAYS + 1:i + 1])


def basket_sizes(markets: Mapping[str, Series]) -> dict[date, int]:
    return {d: sum(eligible(s, d) for s in markets.values()) for d in month_ends(calendar(markets))}


def first_month(sizes: Mapping[date, int]) -> date | None:
    """The first held month from which every decision has at least MIN_MARKETS markets."""
    start = None
    for day in sorted(sizes):
        if sizes[day] < MIN_MARKETS:
            start = None
        elif start is None:
            start = (day.replace(day=1) + timedelta(days=32)).replace(day=1)
    return start


def capped(shares: Mapping[str, float], cap: float = CAP) -> dict[str, float]:
    """Shares summing to one with none above ``cap``; the excess goes to the others in proportion."""
    total = sum(shares.values())
    out = {s: v / total for s, v in shares.items()}
    fixed: set[str] = set()
    while True:
        over = {s for s in out if s not in fixed and out[s] > cap + 1e-12}
        if not over:
            return out
        fixed |= over
        free = sum(shares[s] for s in out if s not in fixed)
        room = 1 - cap * len(fixed)
        out = {s: cap if s in fixed else shares[s] / free * room for s in out}


def weights(markets: Mapping[str, Series], day: date, signs: Mapping[str, int] | None = None) -> dict[str, float]:
    """Inverse-volatility shares, long when the market is above its price ``LOOKBACK`` trading days ago, else short.
    ``signs`` replaces the trend for the shown books."""
    members = [s for s in markets if eligible(markets[s], day)]
    if len(members) < MIN_MARKETS:
        raise DataFault(f"{len(members)} markets on {day}, fewer than {MIN_MARKETS}")
    at = {s: markets[s].position(day) for s in members}
    share = capped({s: 1 / series_vol(markets[s], at[s]) for s in members})
    if signs is None:
        signs = {s: 1 if markets[s].adjusted[at[s]] > markets[s].adjusted[at[s] - LOOKBACK] else -1 for s in members}
    return {s: share[s] * signs[s] for s in members}


def simulate(markets: Mapping[str, Series], start: date, end: date,
             signs: Mapping[str, int] | None = None) -> dict[date, dict[str, float]]:
    """Daily ``gross``, ``cost``, ``funding`` and ``net`` per unit of total position."""
    days = calendar(markets)
    decisions = set(month_ends(days))
    book: dict[str, float] = {}
    pending: dict[str, float] | None = None
    out: dict[date, dict[str, float]] = {}
    for previous, day in zip(days, days[1:]):
        if day > end:
            break
        gross = sum(w * markets[s].by_day.get(day, 0.0) for s, w in book.items())
        nights = (day - previous).days
        funding = sum(w for s, w in book.items() if w > 0 and s not in NO_FUNDING) * FUNDING_ANNUAL * nights / 365
        cost = COST * sum(abs(w * markets[s].by_day.get(day, 0.0)) for s, w in book.items())   # back to its size
        if pending is not None:                          # decided on the previous trading day, traded at this close
            cost += COST * sum(abs(pending.get(s, 0.0) - book.get(s, 0.0)) for s in set(pending) | set(book))
            book, pending = pending, None
        if day >= start:
            out[day] = {"gross": gross, "cost": cost, "funding": funding, "net": gross - cost - funding}
        if day in decisions and day >= start - timedelta(days=STALE_DAYS):
            pending = weights(markets, day, signs)
    return out


def _p_two_sided(values: Sequence[float]) -> float | None:
    if len(values) < 2 or statistics.stdev(values) == 0:
        return None
    t = statistics.fmean(values) / (statistics.stdev(values) / math.sqrt(len(values)))
    return math.erfc(abs(t) / math.sqrt(2))


def verdict(months: Mapping[str, float]) -> dict[str, Any]:
    """The registered rule on the monthly net returns: both lines, or the family closes."""
    values = list(months.values())
    recent = [v for m, v in months.items() if m >= RECENT_FROM.strftime("%Y-%m")]
    mean = statistics.fmean(values)
    p = xsb.one_sided_p(mean, _p_two_sided(values))
    enough = p is not None and p <= ALPHA_ONE_SIDED
    since = bool(recent) and statistics.fmean(recent) > 0
    return {"p_one_sided": None if p is None else round(p, 5), "mean_above_zero": enough,
            "above_zero_since_2010": since, "verdict": "LEG_PASS" if enough and since else "LEG_FAIL"}


def describe(daily: Mapping[date, Mapping[str, float]], start: date, end: date) -> dict[str, Any]:
    sharpe, values = bs.annual_sharpe(daily, start, end)
    recent, _ = bs.annual_sharpe(daily, RECENT_FROM, end)
    years = len(values) / 12
    total = lambda key: sum(r[key] for r in daily.values()) * 100  # noqa: E731
    return {"annual_sharpe": sharpe, "annual_sharpe_since_2010": recent, "months": len(values),
            "net_pct_per_year": round(sum(values) / years * 100, 2),
            "volatility_pct_per_year": round(statistics.stdev(values) * math.sqrt(12) * 100, 2),
            "gross_pct_per_year": round(total("gross") / years, 2), "cost_pct_per_year": round(total("cost") / years, 2),
            "funding_pct_per_year": round(total("funding") / years, 2),
            "max_drawdown_pct": round(fb.max_drawdown({d: r["net"] for d, r in daily.items()}) * 100, 2)}


def measure(markets: Mapping[str, Series], start: date = START, end: date = END) -> dict[str, Any]:
    daily = simulate(markets, start, end)
    _, values = bs.annual_sharpe(daily, start, end)
    months = dict(zip(bs._complete_months(start, end), values))
    decades: dict[str, list[float]] = {}
    for month, value in months.items():
        decades.setdefault(month[:3] + "0s", []).append(value)
    long_book = describe(simulate(markets, start, end, dict.fromkeys(markets, 1)), start, end)
    drawn = []
    for k in range(RANDOM_BOOKS):
        rng = random.Random(f"{SPEC}|trend|{k}")
        signs = {s: rng.choice((1, -1)) for s in sorted(markets)}
        drawn.append(bs.annual_sharpe(simulate(markets, start, end, signs), start, end)[0])
    own = describe(daily, start, end)
    return {**verdict(months), **own, "span": [start.isoformat(), end.isoformat()],
            "decades_net_pct_per_year": {d: round(statistics.fmean(v) * 1200, 2) for d, v in decades.items()},
            "shown_only": {"always_long": long_book,
                           "random_sign_annual_sharpes": sorted(v for v in drawn if v is not None)}}


def faults(markets: Mapping[str, Series]) -> dict[str, list[str]]:
    """Days whose move is too large to be a price. The dates only: no size and no sign."""
    found = {s: [d.isoformat() for d, r in zip(m.days, m.returns) if abs(r) > MAX_DAY_MOVE] for s, m in markets.items()}
    return {s: v for s, v in found.items() if v}


def check(root: Path) -> dict[str, Series]:
    if files_digest(root) != FILES_SHA256:
        raise DataFault("the files are not the registered ones")
    markets = load(root)
    if first_month(basket_sizes(markets)) != START or calendar(markets)[-1] < END - timedelta(days=STALE_DAYS):
        raise DataFault("the files do not give the registered window")
    bad = faults(markets)
    if bad:
        raise DataFault(f"a day moved more than {MAX_DAY_MOVE:.0%}: {bad}")
    return markets


def plan(root: Path) -> dict[str, Any]:
    markets = load(root)
    sizes = basket_sizes(markets)
    per_year: dict[int, list[int]] = {}
    for day, n in sizes.items():
        per_year.setdefault(day.year, []).append(n)
    return {"files_sha256": files_digest(root), "first_month": str(first_month(sizes)), "faults": faults(markets),
            "series": {s: [m.days[0].isoformat(), m.days[-1].isoformat(), len(m.days)] for s, m in markets.items()},
            "markets_per_year_min": {y: min(v) for y, v in per_year.items()}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="multi_asset_trend", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("plan", "run"))
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    args = parser.parse_args(argv)
    root = source_dir(args.cache or xsb._archive_default().parent)
    try:
        if args.command == "plan":
            print(json.dumps(plan(root), indent=1))
            return EXIT_OK
        if not xsb._in_sandbox():
            print("refused: runs in the research sandbox only (scripts/research/sandbox_run.sh)", file=sys.stderr)
            return EXIT_USAGE
        markets = check(root)
    except (DataFault, OSError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return EXIT_BLOCKED
    report = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "source": f"{SOURCE_REPO}@{SOURCE_SHA}",
              "files_sha256": FILES_SHA256, "lookback": LOOKBACK, "cost_per_unit_traded": COST,
              "funding_annual_long": round(FUNDING_ANNUAL, 5), **measure(markets)}
    print(json.dumps(report, indent=1, sort_keys=True))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
