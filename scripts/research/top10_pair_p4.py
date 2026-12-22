"""P4 on the top-10 book: the three doors that read no return.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` section 266, on the frame of section 226 and the name written in
section 265.4. Nothing here computes a return of any book: the command builds weekly weights and counts, and stops.
P2's and P1's modules (``top10_pair``, ``top10_pair_p1``) and their constants are not touched; the doors are P1's
functions, given P4's legs, side and list.

- **The score:** over the names the book can rank that week, the rank of the perp's 30-day average trade size plus
  the reversed rank of its 30-day funding. The book buys the high side (:data:`LONG_HIGH`): large tickets and low
  funding are bought, small tickets and high funding are sold.
- **The lines are the frame's, the same objects P2's and P1's doors read:** the book stands in each registered
  year, both legs have a value for :data:`COVER_SHARE` of every span year's member-days, and no listed book's weekly
  weights are the score's again (:data:`OVERLAP_MAX`, over at least :data:`MIN_COMPARED` decisions).
- **The list:** the nine variables struck on every tier, the two legs, and the registered variables of the records
  the form's line 5 names (:data:`NEAREST`): funding's 7-day window, the map's other two leads, the premium, and the
  two momentum windows the weak point of section 265.4 names. A momentum book is laid beside as weights only.
- **A leg or a listed variable with no value anywhere in the span** is a series that was not loaded: the command
  stops with nothing printed.
- **The market:** the perp bars with funding and trade flow, the spot bars and the spot pairs' flow
  (``signal_lab.hold_spot_flow``), then the premium index of the coins the universe ever holds, cut at the span's
  end (:func:`attach_premium`). Weights on the search span only.
- **Never:** a return; another form, window, leg, side or list after a count; P2's or P1's list or lines moved.
"""

from __future__ import annotations

import argparse
import json
import os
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
from scripts.research import signal_lab as lab  # noqa: E402
from scripts.research import strategy_ladder as sl  # noqa: E402
from scripts.research import top10_door as td  # noqa: E402
from scripts.research import top10_pair as tp  # noqa: E402
from scripts.research import top10_pair_p1 as p1  # noqa: E402

SPEC = "TOP10_PAIR_P4_V0.1"
SPAN = sl.SPAN
LEGS: p1.Legs = (("trade_size_30", 1), ("funding_30", -1))   # (registered variable, 1: its rank, -1: reversed)
LONG_HIGH = True                           # the high side of the score is bought
COVER_SHARE = tp.COVER_SHARE               # the frame's lines, the objects P2's and P1's doors read (section 226.2)
OVERLAP_MAX = tp.OVERLAP_MAX
MIN_COMPARED = tp.MIN_COMPARED
STRUCK = tp.STRUCK
# The legs, then the form's line 5 (section 265.4): H-F1's and H-F2's funding window, the map's other two leads, the
# premium funding is computed from, and the two momentum windows a high-funding leg could lean on.
NEAREST = ("trade_size_30", "funding_30", "funding_7", "illiquidity_30", "spot_trade_size_30", "premium_30",
           "momentum_7", "momentum_30")
ATTACHED = ("spot_flow", "premium")        # what signal_lab.last_day does not look at


def listed() -> tuple[str, ...]:
    """The single-variable books the score is laid beside: the nine struck on every tier, by code, then
    :data:`NEAREST`."""
    return p1.listed(NEAREST)


def doors(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The registered run: P4's three doors, counted by P1's functions."""
    return p1.doors_of(market, monthly, LEGS, LONG_HIGH, listed(), {}, span)


def without_values(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> list[str]:
    """The legs and listed variables with no value at any member-decision of the span: a series that was not loaded
    would otherwise read as a door that closed."""
    registry = lab.variables()
    days = tp.decisions(monthly, span)
    names = dict.fromkeys([name for name, _way in LEGS] + list(listed()))
    return [name for name in names
            if not any(registry[name][1](market, symbol, day) is not None for day, members in days for symbol in members)]


def attach_premium(market: xsb.Market, cache: Path, symbols: Sequence[str], end: date) -> xsb.Market:
    """Hang the premium index of ``symbols`` alone, cut at ``end``, by the registered reader
    (``signal_lab.read_premium``)."""
    market.premium = lab.read_premium(cache, sorted(set(symbols)), end)
    return market


def last_day(market: xsb.Market) -> date | None:
    """The last day anything attached reaches: ``signal_lab.last_day``, and the spot pairs' flow and the premium,
    which it does not look at."""
    days = [d for d in (lab.last_day(market),) if d is not None]
    for name in ATTACHED:
        days += [max(v) for v in (getattr(market, name, None) or {}).values() if v]
    return max(days) if days else None


def _emit(body: Mapping[str, Any], market: xsb.Market) -> None:
    head = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": "doors",
            "span": [d.isoformat() for d in SPAN], "reads": "inputs only: weights and counts, no return",
            **xsb.provenance(), "last_day_read": last_day(market).isoformat()}
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_pair_p4", description=__doc__.splitlines()[0])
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
    market = attach_premium(market, cache, held, SPAN[1])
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
