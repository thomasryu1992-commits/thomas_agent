"""Carry timing (loop §397): does a high dated-futures basis on BTC mark weeks to hold the always-long BTC + ETH
book at nothing, and a low one weeks to hold it at twice its size?

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` §397 (Thomas 2026-12-16: "예, 사전 등록" to §396.9). The line
is BIS Working Paper 1087 (Schmeling, Schrimpf, Todorov): a higher crypto carry predicts lower spot returns to the
contract's expiry, stronger at three months (in-sample, 2019-03 .. 2022-01, its Section 2.4.1 and the paragraph
before its conclusion). The form is L29's (``timing_labels``): the judged excess ``2·s·v`` over the base book's
shares ``v``, ``s = +1`` good, ``−1`` cut, no label no excess.

- **The value** at decision ``d``: the annualised basis ``(F/S − 1)·365/τ`` of the BTCUSDT quarterly contract with
  a bar on ``d`` whose days to delivery ``τ`` lie in [:data:`MIN_TAU`, :data:`MAX_TAU`], the one nearest
  :data:`TARGET_TAU` (a tie goes to the earlier delivery); ``F`` and ``S`` are the contract's and the Binance spot
  daily closes of ``d``. None without such a contract or a spot bar. The paper's constant three-month maturity
  needs two listed contracts around 90 days, and the cache holds that on 77 of the 209 Sundays from 2021-01-03 to
  2024-12-29 (most in 2023 – 2024); one in the band exists on 170. The rule was fixed from those counts (dates only),
  never from a level or a return.
- **The state:** the value against the median of the values of the :data:`HISTORY` earlier decisions, with at least
  :data:`MIN_HISTORY` of them; above it is the cut state (the paper's direction, never flipped).
- **The base book:** BTCUSDT and ETHUSDT perpetuals, always long, inverse 30-day volatility shares, weekly.
- **Nothing after** :data:`CUT` is read: contract and spot files are opened only for months up to it, and every bar
  kept is asserted to be on or before it.

Order, fixed before anything is read (§397.3): overlap (no return) → counts (no return) → stop and ask Thomas once
→ 600 null books → 200 planted books → the real book once. This module carries the first two; the commands after
them do not exist until Thomas answers, and their definitions are fixed in §397.3.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import dataclass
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
from scripts.research import momentum_basket_screen as mbs  # noqa: E402
from scripts.research import quarterly_carry as qc  # noqa: E402
from scripts.research import signal_lab as lab  # noqa: E402
from scripts.research import timing_labels as tl  # noqa: E402
from scripts.research import trend_book_search as tbs  # noqa: E402
from scripts.research import vol_managed as vm  # noqa: E402

SPEC = "CARRY_TIMING (STRATEGY_DISCOVERY_LOOP §397)"
SPAN = vm.SPAN                                # 2020-01-01 .. 2024-12-31: the search span, unlabelled before the data
CUT = SPAN[1]
LABEL_BASE = "BTCUSDT"                        # the paper's reported regressor
BOOK = ("BTCUSDT", "ETHUSDT")                 # the base book, both in the top 10 throughout
TARGET_TAU = 90
MIN_TAU = 30
MAX_TAU = 120
HISTORY = 52                                  # earlier decisions the median is taken over (L29's)
MIN_HISTORY = 26
OVERLAP_CLOSE = tl.OVERLAP_CLOSE              # |r| at 0.5 or above closes
MAX_YEAR_DRIFT = tl.MAX_YEAR_DRIFT
MIN_YEAR_LABELS = tl.MIN_YEAR_LABELS


@dataclass(frozen=True, slots=True)
class Dated:
    symbol: str
    delivery: date
    closes: dict[date, float]


# --- reading, never past the cut -------------------------------------------------------------------------------

def _file_month(path: Path) -> tuple[int, int] | None:
    """``SYMBOL-1d-YYYY-MM.zip`` → ``(YYYY, MM)``; None for any other name."""
    parts = path.stem.rsplit("-", 2)
    if len(parts) != 3 or not (parts[1].isdigit() and parts[2].isdigit()):
        return None
    return int(parts[1]), int(parts[2])


def read_closes(folder: Path, cut: date = CUT) -> dict[date, float]:
    """Daily closes from the monthly zips of months up to ``cut`` only; asserts nothing after ``cut`` is kept."""
    out: dict[date, float] = {}
    for path in sorted(folder.glob("*.zip")) if folder.exists() else []:
        month = _file_month(path)
        if month is None or month > (cut.year, cut.month):
            continue
        for row in xsb._rows(path):
            try:
                day = xsb._utc_day(float(row[0]))
                close = float(row[4])
            except (ValueError, IndexError):
                continue                      # the header row
            if close > 0 and day <= cut:
                out[day] = close
    assert all(d <= cut for d in out), "a bar after the cut"
    return out


def read_label_inputs(cache: Path, base: str = LABEL_BASE, cut: date = CUT) -> tuple[dict[date, float], list[Dated]]:
    """``(spot closes, dated contracts)`` for one base: days before delivery only, nothing after ``cut``."""
    spot = read_closes(cache / qc.SPOT_ARCHIVE / xsb.KLINES_KIND / base, cut)
    folder = cache / "archive" / xsb.KLINES_KIND
    contracts = []
    for path in sorted(folder.glob(f"{base}_*")) if folder.exists() else []:
        if qc.CONTRACT.fullmatch(path.name) is None:
            continue
        delivery = qc.delivery_of(path.name)
        closes = {d: c for d, c in read_closes(path, cut).items() if d < delivery}
        if closes:
            contracts.append(Dated(symbol=path.name, delivery=delivery, closes=closes))
    contracts.sort(key=lambda c: c.delivery)
    return spot, contracts


# --- the label ------------------------------------------------------------------------------------------------

def basis(spot: Mapping[date, float], contracts: Sequence[Dated], day: date) -> float | None:
    """The annualised basis of the contract nearest :data:`TARGET_TAU` days within the band, or None."""
    s = spot.get(day)
    if s is None:
        return None
    best: tuple[int, date, float] | None = None
    for c in contracts:
        tau = (c.delivery - day).days
        f = c.closes.get(day)
        if f is None or not MIN_TAU <= tau <= MAX_TAU:
            continue
        key = (abs(tau - TARGET_TAU), c.delivery)
        if best is None or key < best[:2]:
            best = (key[0], key[1], (f / s - 1.0) * 365.0 / tau)
    return None if best is None else best[2]


def values(spot: Mapping[date, float], contracts: Sequence[Dated], days: Sequence[date]) -> dict[date, float | None]:
    return {d: basis(spot, contracts, d) for d in days}


def states(value: Mapping[date, float | None], days: Sequence[date]) -> dict[date, int | None]:
    """``+1`` good, ``−1`` cut (above the median of the earlier :data:`HISTORY` decisions' values), None unlabelled."""
    ordered = sorted(days)
    out: dict[date, int | None] = {}
    for i, d in enumerate(ordered):
        now = value.get(d)
        earlier = [v for v in (value.get(e) for e in ordered[max(0, i - HISTORY):i]) if v is not None]
        if now is None or len(earlier) < MIN_HISTORY:
            out[d] = None
            continue
        out[d] = -1 if now > statistics.median(earlier) else 1
    return out


def availability(value: Mapping[date, float | None], state: Mapping[date, int | None]) -> dict[str, Any]:
    """Per year: decisions, valued, labelled. No level and no return is reported."""
    years: dict[str, dict[str, int]] = {}
    for d in sorted(value):
        y = years.setdefault(str((d + timedelta(days=1)).year), {"decisions": 0, "valued": 0, "labelled": 0})
        y["decisions"] += 1
        y["valued"] += value[d] is not None
        y["labelled"] += state.get(d) is not None
    return {"years": years, "first_label": min((d for d, s in state.items() if s is not None), default=None)}


# --- the base book's shares -------------------------------------------------------------------------------------

def shares(market: xsb.Market, day: date) -> dict[str, float]:
    """Inverse 30-day volatility shares of :data:`BOOK`; empty unless both have one."""
    vols = {s: mbs.trailing_vol(market, s, day) for s in BOOK}
    if any(v is None for v in vols.values()):
        return {}
    total = sum(1 / v for v in vols.values())
    return {s: (1 / v) / total for s, v in sorted(vols.items())}


# --- the gates without a return ---------------------------------------------------------------------------------

def overlap(state: Mapping[date, int | None], references: Mapping[str, Mapping[date, float]]) -> dict[str, Any]:
    """The weekly correlation of the label's excess net exposure ``2s`` with every reference's; ``|r|`` at
    :data:`OVERLAP_CLOSE` or above closes."""
    mine = {d: bs.POSITION_TOTAL * s for d, s in state.items() if s is not None}
    rows = {}
    for name, ref in references.items():
        weeks = sorted(set(mine) & set(ref))
        rows[name] = {"weeks": len(weeks), "correlation": vm._corr([mine[d] for d in weeks], [ref[d] for d in weeks])}
    worst = max((abs(r["correlation"]) for r in rows.values() if r["correlation"] is not None), default=None)
    return {"against": rows, "unread_weeks": sum(1 for s in state.values() if s is None),
            "passes": worst is not None and worst < OVERLAP_CLOSE, "close_at_abs": OVERLAP_CLOSE}


def references(market: xsb.Market, members, span_days: Sequence[date], l28: Mapping[date, dict],
               l29: Mapping[str, Mapping[date, int | None]]) -> dict[str, dict[date, float]]:
    """The closed records the label is set against: T01 · T02 and L28 exactly as L29 built them on the top 30,
    and the four L29 axes' ``2s``."""
    out: dict[str, dict[date, float]] = {}
    for name, lookback in tbs.DEFINITIONS.items():
        row = {}
        for day in span_days:
            share, rets = tbs.shares(market, members.get(date(day.year, day.month, 1), ()), day, lookback)
            if share:
                row[day] = -bs.POSITION_TOTAL * sum(v for s, v in share.items() if rets[s] <= 0)
        out[name] = row
    out["L28"] = {d: bs.POSITION_TOTAL * (r["k"] - 1.0) for d, r in l28.items()
                  if d in set(span_days) and r.get("target") is not None and r.get("sigma") is not None}
    for axis in tl.AXES:
        out[f"L29.{axis}"] = {d: bs.POSITION_TOTAL * s for d, s in l29[axis].items() if s is not None}
    return out


def counts(state: Mapping[date, int | None], share: Mapping[date, Mapping[str, float]],
           span_days: Sequence[date]) -> dict[str, Any]:
    """L29's counts for this one label, no return read: per year the labelled, good and cut decisions, flips and
    the signed mean of ``s``; each state's decisions and spells; the paper cost of trading the excess."""
    unit = (xsb.cost.DEFAULT_TAKER_FEE_BPS + xsb.cost.DEFAULT_SLIPPAGE_BPS) / 10_000   # the engine's own
    n_years = len(bs._complete_months(*SPAN)) / 12
    days = sorted(span_days)
    years: dict[str, dict[str, Any]] = {}
    held: dict[str, float] = {}
    paper, previous = 0.0, None
    for day in days:
        s = state[day]
        y = years.setdefault(str((day + timedelta(days=1)).year), {"decisions": 0, "unlabelled": 0, "good": 0,
                                                                     "cut": 0, "flips": 0, "signed": []})
        y["decisions"] += 1
        if s is None:
            y["unlabelled"] += 1
        else:
            y["good" if s > 0 else "cut"] += 1
            y["signed"].append(s)
            y["flips"] += previous is not None and s != previous
            previous = s
        target = tl.excess_weights(share.get(day, {}), s)
        paper += sum(abs(target.get(k, 0.0) - held.get(k, 0.0)) for k in set(held) | set(target)) * unit
        held = target
    drift = 0.0
    for y in years.values():
        signed = y.pop("signed")
        y["mean_s"] = round(statistics.fmean(signed), 4) if signed else None
        if len(signed) >= MIN_YEAR_LABELS:
            drift = max(drift, abs(y["mean_s"]))
    positions = {v: [i for i, d in enumerate(days) if state[d] == v] for v in (1, -1)}
    whole = {("good" if v > 0 else "cut"): {"decisions": len(p), "spells": lab.spells(p)} for v, p in positions.items()}
    thin = any(w["decisions"] < lab.MIN_DECISIONS or w["spells"] < lab.MIN_SPELLS for w in whole.values())
    paper_pct = paper * 100 / bs.POSITION_TOTAL / n_years
    stops = drift >= MAX_YEAR_DRIFT or thin or paper_pct >= bs.ENTRY_RETURN_TOTAL_PCT
    return {"years": years, "states": whole, "largest_year_drift": round(drift, 4),
            "paper_cost_total_position_annual_pct": round(paper_pct, 3),
            "stop": {"year_drift_ceiling": MAX_YEAR_DRIFT, "spell_minimum": [lab.MIN_DECISIONS, lab.MIN_SPELLS],
                     "paper_cost_ceiling_pct": bs.ENTRY_RETURN_TOTAL_PCT, "thin": thin, "stops": stops}}


def _read(path: Path | None) -> dict[str, Any] | None:
    return None if path is None else json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="carry_timing", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("carry-overlap", "carry-counts"))
    parser.add_argument("--overlap", type=Path, default=None)
    parser.add_argument("--cache", type=Path, default=None, help="default: $RESEARCH_CACHE")
    args = parser.parse_args(argv)
    if not xsb._in_sandbox():
        print("refused: runs in the research sandbox only (scripts/research/sandbox_run.sh)", file=sys.stderr)
        return EXIT_USAGE
    over = _read(args.overlap)
    if args.command == "carry-counts" and not (over and over.get("overlap", {}).get("passes")):
        print("refused: needs a passing --overlap first", file=sys.stderr)
        return EXIT_USAGE
    try:
        bs.check_development_span(SPAN)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_USAGE
    archive = xsb._archive_default()
    cache = args.cache or archive.parent
    snapshot = xsb.read_contract_types(archive)
    if snapshot is None:
        print(f"BLOCKED: no readable {xsb.CONTRACT_TYPES_FILENAME} under {archive}", file=sys.stderr)
        return EXIT_BLOCKED
    spot, contracts = read_label_inputs(cache)
    if not spot or not contracts:
        print(f"BLOCKED: no {LABEL_BASE} spot or dated contract under {cache}", file=sys.stderr)
        return EXIT_BLOCKED
    market = xsb.load_market(archive)
    market.contract_types = snapshot[0]
    market = bs.cut(market, CUT)                         # before anything is computed
    span_days = vm.decisions(*SPAN)
    value = values(spot, contracts, span_days)
    state = states(value, span_days)
    report: dict[str, Any] = {"measured_at": timeutil.utc_now_iso(), **xsb.provenance(), "spec": SPEC,
                              "command": args.command, "availability": availability(value, state)}
    if args.command == "carry-overlap":
        members = vm.monthly(market, vm.HISTORY_START, CUT)
        l28 = vm.scales(market, members, vm.decisions(vm.HISTORY_START, CUT))
        labels = lab.scenario_labels(market, lab.tier_members(market, SPAN)["top30"], span_days, SPAN)
        report["overlap"] = overlap(state, references(market, members, span_days, l28, tl.states(labels, span_days)))
    else:
        report["counts"] = counts(state, {d: shares(market, d) for d in span_days}, span_days)
    print(json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False, default=str))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
