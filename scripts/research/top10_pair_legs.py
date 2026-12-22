"""Thirteen pairs on the top-10 book: do the two readings move together across the names? Inputs only.

``docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md`` section 268, on the frame of section 226 and the arithmetic of
section 228.3. Nothing here computes a return or a weight of any book: the command reads two registered variables
over the names the book could rank that week, takes their rank correlation, and stops at the median.

- **Why:** a score of two added ranks is another book than its legs' only when, on the side the score sets them, the
  legs disagree across the names (section 228.3). Two of the three names sent to the doors closed there. This count
  says which pairs have that room at all, before any story is written.
- **The pairs:** every pair of :data:`VARIABLES` less :data:`LEFT_OUT` (P1's pair, and the reading P3 is made of).
  The 30-day level stands for each reading; no other window or form is counted.
- **The number:** at each weekly decision where at least :data:`MIN_NAMES` names carry both readings (the names
  ``top10_pair.rankable`` gives: a book on the pair would stand), Spearman's rank correlation of the two readings as
  read; then the median over the decisions. It is the ``leg_rank_correlation_median`` the doors already print.
- **The line:** a median of :data:`LINE` in size, either sign. Over it with a plus sign the legs move together and
  the score with room is one rank plus the other reversed; with a minus sign, the two ranks added. The line is a
  proxy for the overlap door, not the door.
- **Not counted:** a pair without :data:`COVER_SHARE` of a span year's member-days, or with fewer than
  :data:`MIN_COMPARED` decisions. That is "not counted", never "does not reach".
- **Never:** a return, a weight, a book; another window, form, line or set of variables after the count.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import statistics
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
from scripts.research import top10_book as tb  # noqa: E402
from scripts.research import top10_door as td  # noqa: E402
from scripts.research import top10_pair as tp  # noqa: E402
from scripts.research import top10_pair_p1 as p1  # noqa: E402

SPEC = "TOP10_PAIR_LEGS_V0.1"
SPAN = sl.SPAN
# Six of the thirteen readings section 228.4 leaves: two fail the coverage door (section 257.2), listing age is
# H-L1's, three are the map's lead, the premium is what funding is computed from (section 268.2).
VARIABLES = ("volume_growth_30", "spread_30", "funding_30", "spot_share_30", "taker_buy_share_30", "spot_taker_share_30")
LEFT_OUT = (("taker_buy_share_30", "spot_taker_share_30"),    # P1's pair, closed at the overlap door (section 252)
            ("volume_growth_30", "spot_share_30"))            # the reading P3 is made of, not sent (section 253)
LINE = 0.30                                # between the two rows of section 228.3 where the added ranks cross 0.5
COVER_SHARE = tp.COVER_SHARE               # the frame's lines, the objects the doors read (section 226.2)
MIN_COMPARED = tp.MIN_COMPARED
MIN_NAMES = tb.MIN_NAMES
TOGETHER = "one rank plus the other reversed"      # the score with room when the legs move together
APART = "the two ranks added"                      # and when they move apart


def pairs() -> tuple[tuple[str, str], ...]:
    """The registered pairs, in the order of :data:`VARIABLES`."""
    out = tuple(pair for pair in itertools.combinations(VARIABLES, 2) if set(pair) not in [set(p) for p in LEFT_OUT])
    if len(out) != len(VARIABLES) * (len(VARIABLES) - 1) // 2 - len(LEFT_OUT):
        raise ValueError("a pair left out is not a pair of the registered variables")
    return out


def correlations(market: xsb.Market, monthly: Mapping[date, Sequence[str]], reads: Sequence[lab.Variable],
                 span: tuple[date, date] = SPAN) -> tuple[int, list[float]]:
    """The decisions where the book could rank :data:`MIN_NAMES` names on both readings, and at each the rank
    correlation of the two readings as read (none where a reading has no spread)."""
    stood, out = 0, []
    for day, members in tp.decisions(monthly, span):
        rows, _, _ = tp.rankable(market, members, day, reads)
        if len(rows) < MIN_NAMES:
            continue
        stood += 1
        value = lab.rank_correlation([(row[0], row[1]) for row in rows.values()])
        if value is not None:
            out.append(value)
    return stood, out


def read_pair(stood: int, values: Sequence[float], covered: bool) -> dict[str, Any]:
    """One pair's line of the table. ``reaches`` is None for a pair that is not counted."""
    counted = covered and len(values) >= MIN_COMPARED
    median = statistics.median(values) if values else None
    quartiles = statistics.quantiles(values, n=4) if len(values) >= 2 else None
    reaches = (abs(median) >= LINE) if counted else None
    return {"decisions_with_names": stood, "decisions": len(values), "counted": counted,
            "median": round(median, 4) if median is not None else None,
            "quartiles": [round(quartiles[0], 4), round(quartiles[2], 4)] if quartiles else None,
            "reaches": reaches, "score_with_room": (TOGETHER if median > 0 else APART) if reaches else None}


def count(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The registered count: every pair's median, its coverage, and which pairs reach the line."""
    registry = lab.variables()
    table: dict[str, Any] = {}
    for a, b in pairs():
        reads = [registry[a][1], registry[b][1]]
        cover = tp.coverage(market, monthly, reads, span)
        stood, values = correlations(market, monthly, reads, span)
        table[f"{a}|{b}"] = {**read_pair(stood, values, cover["passes"]),
                             "coverage": {year: row["share"] for year, row in cover["years"].items()},
                             "covered": cover["passes"]}
    return {"pairs": table, "line": LINE, "min_compared": MIN_COMPARED, "min_names": MIN_NAMES,
            "cover_share": COVER_SHARE, "variables": list(VARIABLES), "left_out": [list(p) for p in LEFT_OUT],
            "reaching": [name for name, row in table.items() if row["reaches"]],
            "not_counted": [name for name, row in table.items() if not row["counted"]], "reads_returns": False}


def without_values(market: xsb.Market, monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> list[str]:
    """The variables with no value at any member-decision of the span: a series that was not loaded would otherwise
    read as a pair that is not counted."""
    registry = lab.variables()
    days = tp.decisions(monthly, span)
    return [name for name in VARIABLES
            if not any(registry[name][1](market, symbol, day) is not None for day, members in days for symbol in members)]


def _emit(body: Mapping[str, Any], market: xsb.Market) -> None:
    head = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": "count",
            "span": [d.isoformat() for d in SPAN], "reads": "inputs only: two readings' rank correlation, no return, no weight",
            **xsb.provenance(), "last_day_read": p1.last_day(market).isoformat()}
    print(json.dumps({**head, **body}, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="top10_pair_legs", description=__doc__.splitlines()[0])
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
    empty = without_values(market, monthly)
    if empty:
        print(f"BLOCKED: no value anywhere in the span for {', '.join(empty)}; nothing is counted", file=sys.stderr)
        return EXIT_BLOCKED
    _emit(count(market, monthly), market)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
