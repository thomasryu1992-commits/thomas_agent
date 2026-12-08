"""Monthly data refresh for the screens (funding basis, premium convergence, the two baskets): one command per
finished month.

``docs/proposals/FUNDING_BASIS_V0.2.md`` §9 and ``STRATEGY_SCREEN_GATE_V0.1.md`` §5. After month M ends and its
monthly archive is published, this runs the existing public reads in order. It adds no network read of its own:
every request goes through ``scripts/binance_archive.py`` or ``scripts.research.fetch_public``, which keep their
own rules (checksums, skip-if-present, the IP weight budget, the factory window).

1. The symbol lists: every USDT perp and spot pair in the archive, and each perp's contract type. A perp listed
   this month can rank next month.
2. Every perp's month-M 1d klines. The universe ranks all perps by volume, so a partial fetch would change who is
   a member. When the step ends, the day it asked and its counts go into ``month_asks.json`` beside the contract
   types (:meth:`Refresh.record_ask`): the two basket screens judge nothing until every month they read was
   asked again a week after it ended (``MOMENTUM_BASKET_V0.1`` "수정 (2026-12-04)"). The archive publishes a
   month over days, so the run on the 2nd is not that ask; a rerun of the same command a week on is. A record
   that cannot be written is a warning, never a reason to stop fetching.
3. Month M's spot 1d klines for the spot pair of every perp (the universe needs last month's spot pair).
4. Month M's funding archive and the derivative series (``fetch_public --timeframe 1d``) for the targets:
   the top :data:`TOP_N` by volume in M (next month's candidates), the top in M − 1 (this month's candidates),
   and the v0.1 screen's eleven symbols. Members are a subset: the top by volume, then those with a spot pair.
   Premium convergence's six symbols are among the targets (its funding comes from this archive too).
5. The 1h index, premium and mark bars of premium convergence's six symbols (``fetch_public --timeframe 1h``,
   ``PREMIUM_CONVERGENCE_V0.1.md`` §5), paced like step 4. Its screen window ends 2027-04-30, so this runs for every
   month through ``--month 2027-04``, one month past the funding-basis window.
6. The metrics basket screen's own files (``METRICS_BASKET_SCREEN_V0.1.md``): ``metrics_basket_screen refresh``
   fetches the daily ``metrics`` files and the funding months its window's members need, as far as the klines can
   name members, then rebuilds the daily values. Its window is 2026-10-05..2026-11-30 since 2026-12-08, already
   over: the first run after that change fetches what the window needs, and later runs find the files present.
7. The spread observation's coverage, one line (``SPREAD_OBSERVATION_V0.1.md`` P5): the days held and the days short
   of a full day's samples. It fetches nothing; a sampler that stopped shows here at the latest.

Pacing (lessons of the v0.2 fetch, 2026-11-09): one derivative symbol at a time, :data:`PACE_SECONDS` apart; on
the venue's weight stop, wait :data:`WEIGHT_WAIT_SECONDS` and retry up to :data:`WEIGHT_RETRIES` times. A 429 or
418 stops the whole run. Any other failure (a 400 for a delisted perp) is listed at the end and the run goes on;
the exit code is then BLOCKED. An archive step that fails (a timed-out TLS handshake on 2026-11-09) is retried
:data:`ARCHIVE_RETRIES` times, :data:`ARCHIVE_WAIT_SECONDS` apart, before the run halts. No network
step starts in [07:30, 09:00) UTC (the factory window and the sandbox's own refusal); the run stops there and
prints how to resume. Every step is safe to rerun: present files and cached rows are never fetched again.
Symbol lists are passed as arguments, never through a file, so no last line can be dropped.

It runs on the host as ``claude`` (the sandbox has no network) and writes only under the research cache.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.mvp_runtime import timeutil  # noqa: E402
from runtime.mvp_runtime.cli_common import EXIT_BLOCKED, EXIT_OK, EXIT_USAGE  # noqa: E402
from scripts.research import cross_section_basket as xsb  # noqa: E402
from scripts.research import funding_basis as fb  # noqa: E402
from scripts.research import funding_basis_v02 as v  # noqa: E402
from scripts.research import funding_basis_v021_screen as s21  # noqa: E402
from scripts.research import momentum_basket_screen as mbs  # noqa: E402
from scripts.research import premium_convergence as pc  # noqa: E402

TOP_N = v.TOP_N
PACE_SECONDS = 20
WEIGHT_WAIT_SECONDS = 70
WEIGHT_RETRIES = 2
QUIET_UTC = (dtime(7, 30), dtime(9, 0))
WEIGHT_STOP = "weight this minute"            # fetch_public's message when the IP's minute weight is too high
BAN_CODES = (429, 418)                        # fetch_public stops on these without retry; so does the whole run
ARCHIVE_RETRIES = 2                           # an archive step (data.binance.vision) that fails is retried ...
ARCHIVE_WAIT_SECONDS = 60                     # ... after this pause: every step skips what is already on disk
ARCHIVE = ["scripts/binance_archive.py"]
FETCH_PUBLIC = ["-m", "scripts.research.fetch_public"]
METRICS_SCREEN = ["-m", "scripts.research.metrics_basket_screen", "refresh"]
SPREAD_COVERAGE = ["-m", "scripts.research.spread_sample", "coverage", "--brief"]
# binance_archive's fetch-monthly summary: every count the record of an ask needs, or no record is written
ASK_LINE = re.compile(r"(\d+) symbols, kept (\d+), already present (\d+), missing (\d+)")

Runner = Callable[[list[str]], tuple[int, str]]


class Halt(Exception):
    """Stop the run here; rerunning resumes."""


def month_bounds(key: str) -> tuple[date, date]:
    first = date(int(key[:4]), int(key[5:]), 1)
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


def in_quiet(now: datetime) -> bool:
    return QUIET_UTC[0] <= now.astimezone(timezone.utc).time() < QUIET_UTC[1]


def top_by_volume(volumes: Mapping[str, Mapping[str, float]], month: str, n: int = TOP_N) -> list[str]:
    return [p for p, _ in sorted(volumes.get(month, {}).items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


def targets(volumes: Mapping[str, Mapping[str, float]], month: str) -> list[str]:
    """Derivative and funding targets after month ``month``: its top, last month's top, v0.1's symbols and premium
    convergence's."""
    return sorted(set(top_by_volume(volumes, month)) | set(top_by_volume(volumes, v.prev_month(month)))
                  | set(fb.SYMBOLS) | set(pc.SYMBOLS))


def spot_pairs(perps: Sequence[str], contract_types: Mapping[str, str], spot_listing: set[str]) -> list[str]:
    pairs = {v.spot_pair(p, spot_listing) for p in perps if contract_types.get(p) != v.TRADIFI}
    return sorted(p for p in pairs if p is not None)


def default_runner(argv: list[str]) -> tuple[int, str]:
    done = subprocess.run([sys.executable, *argv], cwd=ROOT, capture_output=True, text=True)
    lines = [ln for ln in (done.stdout + done.stderr).splitlines() if ln.strip()]
    return done.returncode, lines[-1] if lines else ""


@dataclass
class Refresh:
    month: str
    cache: Path
    run: Runner = default_runner
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    sleep: Callable[[float], None] = time.sleep
    say: Callable[[str], None] = print
    failed: list[str] = field(default_factory=list)
    holes: list[date] = field(default_factory=list)   # archive holes in the month (FUNDING_BASIS_V0.2 §10)

    @property
    def archive(self) -> Path:
        return self.cache / "archive"

    @property
    def spot_archive(self) -> Path:
        return self.cache / "archive-spot"

    def _guard(self, next_step: str) -> None:
        if in_quiet(self.now()):
            raise Halt(f"inside the quiet window {QUIET_UTC[0]}–{QUIET_UTC[1]} UTC before {next_step}; "
                       "rerun the same command after 09:00 UTC to resume")

    def _step(self, label: str, argv: list[str]) -> str:
        """Run one archive step, retried; its last output line."""
        for attempt in range(ARCHIVE_RETRIES + 1):
            if attempt:
                self.sleep(ARCHIVE_WAIT_SECONDS)
            self._guard(label)
            rc, last = self.run(argv)
            self.say(f"{label} try {attempt + 1}: rc={rc} {last}")
            if rc == 0:
                return last
        raise Halt(f"{label} failed {ARCHIVE_RETRIES + 1} times (rc={rc}): {last}; rerun the same command to resume")

    def record_ask(self, last: str) -> None:
        """Write when this month's perp klines were asked for and what came back, for the basket screens' asked-again
        rule (``momentum_basket_screen.asks_shortfall``). Only the latest ask of a month is kept. Nothing here may
        stop the fetch: a line without the counts, or a file that cannot be written, is a warning and the month
        stays unasked (the screens then say ``NOT_YET``) until a rerun writes it."""
        path = self.archive / mbs.ASKS_FILENAME
        try:
            counts = ASK_LINE.search(last)
            if counts is None:
                raise ValueError(f"no counts in {last!r}")
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(record, dict) or not isinstance(record.setdefault(xsb.KLINES_KIND, {}), dict):
                    raise ValueError("not a record of asks")
            except FileNotFoundError:
                record = {xsb.KLINES_KIND: {}}
            except ValueError:
                self.say(f"WARNING {path.name} could not be read and is started again: earlier months are unasked "
                         "until their refresh is rerun")
                record = {xsb.KLINES_KIND: {}}
            symbols, kept, present, missing = (int(n) for n in counts.groups())
            record[xsb.KLINES_KIND][self.month] = {
                "asked_at": timeutil.format_iso(self.now()),      # UTC, whatever offset the clock carries
                "symbols": symbols, "kept": kept, "present": present, "missing": missing}
            partial = path.with_suffix(path.suffix + ".part")
            partial.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
            partial.replace(path)
        except (OSError, ValueError, TypeError) as exc:
            self.say(f"WARNING the ask of {self.month} was not recorded ({exc}): the fetch goes on, and the basket "
                     "screens keep this month at NOT_YET until a rerun records it")

    def _monthly(self, kind: str, symbols: Sequence[str], dest: Path, market: str = "um") -> list[str]:
        first, last = month_bounds(self.month)
        argv = [*ARCHIVE, "fetch-monthly", "--kind", kind, "--start", first.isoformat(), "--end",
                last.isoformat(), "--dest", str(dest), "--market", market]
        return argv + (["--symbols", ",".join(symbols)] if symbols else [])

    def derivative(self, symbol: str, timeframe: str = "1d") -> None:
        label = symbol if timeframe == "1d" else f"{symbol} {timeframe}"
        for attempt in range(WEIGHT_RETRIES + 1):
            self._guard(f"fetch_public {label}")
            rc, last = self.run([*FETCH_PUBLIC, "--cache", str(self.cache), "--symbol", symbol,
                                 "--timeframe", timeframe])
            self.say(f"fetch_public {label} try {attempt + 1}: rc={rc} {last}")
            if rc == 0:
                return
            if any(f"answered {code}" in last for code in BAN_CODES):
                raise Halt(f"fetch_public {label}: {last} — the venue is limiting this IP, the whole run stops")
            if WEIGHT_STOP in last and attempt < WEIGHT_RETRIES:
                self.sleep(WEIGHT_WAIT_SECONDS)
                continue
            break                                    # this symbol failed (e.g. a 400 for a delisted perp)
        self.failed.append(label)

    def hourly(self) -> None:
        """Step 5: premium convergence's 1h bars, one symbol at a time, :data:`PACE_SECONDS` apart."""
        for symbol in pc.SYMBOLS:
            self.sleep(PACE_SECONDS)
            self.derivative(symbol, pc.TIMEFRAME)

    def plan_targets(self) -> list[str]:
        perps = json.loads((self.archive / "symbols.json").read_text())
        contract_types = json.loads((self.archive / "contract_types.json").read_text())["contract_types"]
        volumes, traded = v.read_volumes(self.archive, perps, contract_types)
        self.holes = [d for d in s21.archive_holes(traded) if v.month_key(d) == self.month]
        if not volumes.get(self.month):
            raise Halt(f"no perp klines for {self.month} in {self.archive}")
        if len(volumes[self.month]) < TOP_N:
            raise Halt(f"klines for {self.month} hold {len(volumes[self.month])} perps, fewer than {TOP_N}")
        return targets(volumes, self.month)

    def execute(self) -> int:
        self._step("perp symbol list", [*ARCHIVE, "list-symbols", "--dest", str(self.archive)])
        self._step("spot symbol list", [*ARCHIVE, "list-symbols", "--market", "spot", "--dest",
                                        str(self.spot_archive)])
        self._step("contract types", [*ARCHIVE, "contract-types", "--dest", str(self.archive)])
        self.record_ask(self._step("perp klines (all perps)", self._monthly("klines-1d", (), self.archive)))
        perps = json.loads((self.archive / "symbols.json").read_text())
        contract_types = json.loads((self.archive / "contract_types.json").read_text())["contract_types"]
        spot_listing = set(json.loads((self.spot_archive / "symbols.json").read_text()))
        self._step("spot klines", self._monthly("klines-1d", spot_pairs(perps, contract_types, spot_listing),
                                                self.spot_archive, market="spot"))
        wanted = self.plan_targets()
        self.say(f"targets for {self.month}: {len(wanted)} symbols")
        if self.holes:
            self.say(f"WARNING archive holes in {self.month}: {','.join(d.isoformat() for d in self.holes)} — "
                     "klines missing for most perps (FUNDING_BASIS_V0.2 §10); the screen counts them as traded")
        self._step("funding archive", self._monthly("fundingRate", wanted, self.archive))
        for i, symbol in enumerate(wanted):
            if i:
                self.sleep(PACE_SECONDS)
            self.derivative(symbol)
        self.hourly()
        self._step("metrics basket screen files", [*METRICS_SCREEN, "--cache", str(self.cache)])
        self._step("spread observation coverage", [*SPREAD_COVERAGE, "--cache", str(self.cache)])
        if self.failed:
            self.say(f"FAILED after retries: {','.join(self.failed)} — rerun the same command to resume")
            return EXIT_BLOCKED
        self.say(f"done: {self.month}, {len(wanted)} derivative symbols, {len(pc.SYMBOLS)} at {pc.TIMEFRAME}")
        return EXIT_OK


def main(argv: list[str] | None = None, *, today: date | None = None) -> int:
    parser = argparse.ArgumentParser(prog="funding_basis_refresh", description=__doc__.splitlines()[0])
    parser.add_argument("--month", required=True, help="YYYY-MM, a finished month")
    parser.add_argument("--cache", type=Path, default=Path.home() / "research" / "cache")
    parser.add_argument("--plan", action="store_true",
                        help="no network: print the targets from what the cache already holds for --month")
    args = parser.parse_args(argv)
    try:
        first, last = month_bounds(args.month)
    except ValueError:
        print(f"--month takes YYYY-MM, not {args.month!r}", file=sys.stderr)
        return EXIT_USAGE
    if (today or datetime.now(timezone.utc).date()) <= last:
        print(f"refused: {args.month} has not ended; its monthly archive does not exist yet", file=sys.stderr)
        return EXIT_USAGE
    job = Refresh(month=args.month, cache=args.cache)
    try:
        if args.plan:
            wanted = job.plan_targets()
            print(json.dumps({"month": args.month, "targets": wanted, "count": len(wanted),
                              "hourly": list(pc.SYMBOLS)}, indent=1))
            return EXIT_OK
        return job.execute()
    except Halt as halt:
        print(f"HALTED: {halt}", file=sys.stderr)
        return EXIT_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
