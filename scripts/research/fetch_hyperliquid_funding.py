"""Fill the research cache with Hyperliquid's public funding history for the archived ``xyz`` symbols, keyless and paced.

``docs/proposals/RESEARCH_SANDBOX_V0.1.md`` §4.2 (Thomas 2026-12-12: this read is taken on the research side) and
``docs/history/2026-12-12-hyperliquid-funding-fetch.md``, which also registers what ``--count`` reports. It runs on
the host as the ``claude`` account, like ``fetch_public``; the sandbox itself has no network. It does not construct
the runtime's ``HyperliquidCollector`` and does not pass the env-only gate; the runtime never reads this cache.

- **What:** ``fundingHistory`` rows exactly as served (``coin``, ``fundingRate``, ``premium``, ``time``), one per
  line, oldest first, under ``<cache>/hyperliquid/funding/<dex>__<ticker>.jsonl``.
- **Scope:** only :data:`SYMBOLS` (the 133 names the candle archive held on 2026-12-11) and only rows at or after
  :data:`SPAN_START` (2026-01-08 UTC). Any other symbol is refused before a request is made.
- **Paging:** no page size is assumed. Each request starts one millisecond after the newest held row and ends at the
  run's start time; an empty answer ends the symbol. Rows are appended page by page, so a stop loses nothing.
- **Pace:** at most :data:`WEIGHT_PER_MINUTE` request weight in any 60 s (a quarter of the venue's published 1,200
  per IP), at least :data:`MIN_INTERVAL_S` between requests, no key, no retry. Any status other than 200, no answer,
  or a row that is not the documented shape stops the run. This venue documents no used-weight header, so unlike
  ``fetch_public`` nothing here sees what else this IP has spent.
- **The candle archive comes first.** Its hourly fire uses almost the whole per-IP limit for about two minutes, so no
  request is made from :data:`ARCHIVE_BEFORE_S` before a fire is due until :data:`ARCHIVE_AFTER_S` after the fire's
  recorded tick time. The fire's times are read from Claude's read door; a door that does not answer stops the run.
- **Never** inside the factory window (:data:`FACTORY_WINDOW_UTC`).
- **Output:** symbol names, counts, times and file hashes only. No rate and no premium is ever printed.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.mvp_runtime import socket_door, timeutil  # noqa: E402
from runtime.mvp_runtime.errors import MvpRuntimeError  # noqa: E402
from scripts import claude_read  # noqa: E402

BASE = "https://api.hyperliquid.xyz/info"
# The 133 symbols in the candle archive's count of 2026-12-11 (STRATEGY_DISCOVERY_LOOP_V0.1 §332, §346.1). Fixed here
# so the scope is checkable; a symbol listed later is not in it.
SYMBOLS: tuple[str, ...] = tuple("xyz:" + name for name in (
    "AAOI AAPL ACN AMAT AMD AMZN ANT APP ARM ASML AVGO BABA BB BE BIRD BMNR BOT BRENTOIL BX CAMBRICON CBRS CL COHR "
    "COIN COPPER COST CRCL CRWD CRWV CVX CXMT DELL DKNG DRAM EBAY EUR EWJ EWT EWY EWZ GBP GEV GIGADEV GLW GME GOLD "
    "GOOGL HIMS HO HOOD HYUNDAI IBM ICE INTC IREN JIO JP225 JPY KIOXIA KORU KR200 KSTR LITE LLY LRCX LYTE MAGS META "
    "MINIMAX MRNA MRVL MSFT MSTR MU MUU NATGAS NBIS NCLD NET NFLX NIFTY NOK NOW NVDA ORCL OURA PALLADIUM PANW "
    "PLATINUM PLTR PURRDAT QCOM QNT RBLX RDDT RELIANCE RIVN RKLB SHAZ SHEIN SILVER SKHX SKHY SMCI SMH SMSN SNDK SNOW "
    "SNXX SOFTBANK SOXL SOXS SP500 SPCX STRC STX TLT TQQQ TSLA TSM TTWO TWST UMC UNITREE URNM USAR WDC WULF XBI XLE "
    "XYZ100 ZHIPU ZM"
).split())
SPAN_START = datetime(2026, 1, 8, tzinfo=timezone.utc)
SPAN_START_MS = int(SPAN_START.timestamp() * 1000)
ROW_KEYS = frozenset({"coin", "fundingRate", "premium", "time"})

VENUE_WEIGHT_PER_MINUTE = 1200   # the venue's published REST limit per IP
WEIGHT_PER_MINUTE = 300          # a quarter of it: the ratio fetch_public keeps on Binance, chosen here, not measured
BASE_WEIGHT = 20                 # an info request, as documented
ROWS_PER_WEIGHT = 20             # fundingHistory: one more per 20 rows returned (charged rounded up)
FIRST_PAGE_ROWS = 500            # the least a request reserves for; the page size is not documented
MIN_INTERVAL_S = 1.1             # candle_archive.ARCHIVE_REQUEST_INTERVAL_SECONDS, the pace that venue was seen to answer
FACTORY_WINDOW_UTC = (8, 9)      # [08:00, 09:00): the daily factory fires on this host

ARCHIVE_KIND = "candle_archive"
ARCHIVE_BEFORE_S = 120.0         # stop this long before a fire is due: this script's last minute must have aged out
ARCHIVE_AFTER_S = 600.0          # resume this long after the fire's tick time: the pass, then the venue's minute
ARCHIVE_POLL_S = 30.0
ARCHIVE_RECHECK_S = 300.0        # read the door again at least this often (a restart moves the fire's minute)
ARCHIVE_MAX_HOLD_S = 2700.0      # a fire that has not settled in 45 minutes is not a wait, it is a stop

HOUR_MS = 3_600_000


class Stop(Exception):
    """The run must end now (venue status, shape, window, door). Never retried."""


class ArchiveTimes(NamedTuple):
    """The candle archive's schedule as the read door shows it, in epoch seconds."""

    next_run: float
    last_run: float | None
    interval: float


Post = Callable[[dict[str, Any]], tuple[int, str]]
Door = Callable[[], ArchiveTimes]


def urllib_post(body: dict[str, Any]) -> tuple[int, str]:
    request = urllib.request.Request(BASE, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (OSError, http.client.HTTPException) as exc:      # URLError and timeouts are OSError
        raise Stop(f"no answer from the venue ({type(exc).__name__}); stopping without retry") from None


def read_door() -> ArchiveTimes:
    """``candle_archive``'s next and last run from Claude's read door (``schedules``). Anything unclear is a stop."""
    try:
        reply = socket_door.call_door(claude_read.SOCKET, {"command": "schedules", "client_id": claude_read.CLIENT_ID},
                                      deadline_seconds=claude_read.DEADLINE_S)
    except MvpRuntimeError as exc:
        raise Stop(f"the read door did not answer ({exc.reason_code}); the archive's fire time is unknown") from None
    return archive_times(reply)


def archive_times(reply: Any) -> ArchiveTimes:
    rows = ((reply.get("data") or {}).get("enabled") or []) if isinstance(reply, dict) and reply.get("ok") else []
    rows = [row for row in rows if isinstance(row, dict) and row.get("kind") == ARCHIVE_KIND]
    if len(rows) != 1:
        raise Stop(f"the read door shows {len(rows)} enabled {ARCHIVE_KIND} schedule(s), not one")
    row = rows[0]
    try:
        last = row.get("last_run_at")
        return ArchiveTimes(next_run=timeutil.parse_iso(row["next_run_at"]).timestamp(),
                            last_run=None if last is None else timeutil.parse_iso(last).timestamp(),
                            interval=float(row["interval_seconds"]))
    except (KeyError, TypeError, ValueError):
        raise Stop(f"the read door's {ARCHIVE_KIND} row has no readable times") from None


def page_weight(rows: int) -> int:
    return BASE_WEIGHT + -(-rows // ROWS_PER_WEIGHT)


@dataclass
class Pace:
    """One request at a time inside the minute budget and outside the archive's fire. Everything is injectable."""

    post: Post = urllib_post
    door: Door = read_door
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    per_minute: int = WEIGHT_PER_MINUTE
    min_interval: float = MIN_INTERVAL_S
    spent: deque = field(default_factory=deque)
    last: float | None = None
    clear_until: float | None = None     # no door read is needed before this moment
    requests: int = 0
    largest_page: int = 0                # the most rows one answer carried: the page size is not documented
    held_s: float = 0.0

    def _check_window(self) -> None:
        hour = time.gmtime(self.clock()).tm_hour
        if FACTORY_WINDOW_UTC[0] <= hour < FACTORY_WINDOW_UTC[1]:
            raise Stop("inside the factory window (08:00-09:00 UTC)")

    def _stand_clear_of_the_archive(self) -> None:
        """Return only when no fire is due soon, none is running, and the last one's minute has aged out.

        The scheduler moves ``next_run_at`` on when it claims a fire and writes ``last_run_at`` (the claiming tick's
        time) only after the fire ends. So a fire is running while ``last_run_at`` is older than the claimed
        occurrence, and it has ended once ``last_run_at`` catches up. :data:`ARCHIVE_AFTER_S` after that tick time
        covers a pass of up to nine minutes plus the venue's own minute; a slower pass is one the venue is barely
        answering."""
        if self.clear_until is not None and self.clock() < self.clear_until:
            return
        waited = 0.0
        while True:
            times = self.door()
            now = self.clock()
            claimed = times.next_run - times.interval
            if now >= times.next_run - ARCHIVE_BEFORE_S:
                wait = max(times.next_run - now, 0.0) + ARCHIVE_POLL_S
            elif times.last_run is None or times.last_run < claimed:
                wait = ARCHIVE_POLL_S
            elif now < times.last_run + ARCHIVE_AFTER_S:
                wait = times.last_run + ARCHIVE_AFTER_S - now
            else:
                self.clear_until = min(times.next_run - ARCHIVE_BEFORE_S, now + ARCHIVE_RECHECK_S)
                return
            if waited + wait > ARCHIVE_MAX_HOLD_S:
                raise Stop(f"the candle archive's fire has not settled after {int(waited)} s; stopping")
            self.sleep(wait)
            waited += wait
            self.held_s += wait

    def _wait_for_budget(self) -> None:
        now = self.clock()
        if self.last is not None and now - self.last < self.min_interval:
            self.sleep(self.min_interval - (now - self.last))
            now = self.clock()
        # Reserved before the answer, charged after it: by the largest answer seen, never under FIRST_PAGE_ROWS, so a
        # symbol's closing empty answer cannot shrink the next symbol's reservation. The first answer larger than
        # any seen overshoots once by the difference; one answer above ~5,600 rows cannot be held to the budget.
        need = page_weight(max(self.largest_page, FIRST_PAGE_ROWS))
        while True:
            while self.spent and now - self.spent[0][0] >= 60:
                self.spent.popleft()
            if not self.spent or sum(w for _, w in self.spent) + need <= self.per_minute:
                return
            self.sleep(max(0.5, 60 - (now - self.spent[0][0])))
            now = self.clock()

    def get(self, symbol: str, start_ms: int, end_ms: int) -> list[Any]:
        self._check_window()
        self._wait_for_budget()
        self._stand_clear_of_the_archive()      # after the budget's wait, so nothing sleeps between it and the request
        self._check_window()                    # a hold can end inside the window
        now = self.clock()
        self.last = now
        self.requests += 1
        status, body = self.post({"type": "fundingHistory", "coin": symbol, "startTime": start_ms, "endTime": end_ms})
        if status != 200:
            self.spent.append((now, BASE_WEIGHT))
            raise Stop(f"the venue answered {status} for {symbol}; stopping without retry")
        try:
            rows = json.loads(body)
        except ValueError:
            rows = None
        if not isinstance(rows, list):
            self.spent.append((now, BASE_WEIGHT))
            raise Stop(f"the venue's answer for {symbol} is not a list; the shape changed")
        self.spent.append((now, page_weight(len(rows))))
        self.largest_page = max(self.largest_page, len(rows))
        return rows


def funding_path(cache: Path, symbol: str) -> Path:
    return cache / "hyperliquid" / "funding" / (symbol.replace(":", "__") + ".jsonl")


def _times(path: Path) -> list[int]:
    if not path.exists():
        return []
    return [int(json.loads(line)["time"]) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _checked(rows: list[Any], *, symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    """The page as served, or a stop: four keys, this coin, string values, times ascending inside the asked window."""
    previous = start_ms
    for row in rows:
        if not (isinstance(row, dict) and set(row) == ROW_KEYS and row["coin"] == symbol
                and isinstance(row["fundingRate"], str) and isinstance(row["premium"], str)
                and isinstance(row["time"], int) and not isinstance(row["time"], bool)):
            raise Stop(f"{symbol}: a row is not coin/fundingRate/premium/time for this coin; the shape changed")
        if not previous <= row["time"] <= end_ms:
            raise Stop(f"{symbol}: a row's time is outside the asked window or out of order; the paging changed")
        previous = row["time"]
    return rows


def fill(pace: Pace, path: Path, *, symbol: str, now_ms: int) -> int:
    """Append every row after the newest held one, up to ``now_ms``. Returns the rows written."""
    held = _times(path)
    cursor = max(SPAN_START_MS, max(held) + 1) if held else SPAN_START_MS
    written = 0
    while cursor <= now_ms:
        rows = _checked(pace.get(symbol, cursor, now_ms), symbol=symbol, start_ms=cursor, end_ms=now_ms)
        # Only after an answer has parsed: a symbol whose request failed has no file and counts as not asked, and a
        # symbol the venue answered with nothing has an empty one.
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, separators=(",", ":")) + "\n")
        if not rows:
            break
        written += len(rows)
        cursor = rows[-1]["time"] + 1
    return written


def _iso(ms: int) -> str:
    return timeutil.format_iso(datetime.fromtimestamp(ms / 1000, tz=timezone.utc))


def run(pace: Pace, cache: Path, *, symbols: Iterable[str], now_ms: int,
        say: Callable[[str], None] = print) -> dict[str, int]:
    written: dict[str, int] = {}
    for symbol in symbols:
        path = funding_path(cache, symbol)
        written[symbol] = fill(pace, path, symbol=symbol, now_ms=now_ms)
        times = _times(path)
        span = "" if not times else f" ({_iso(min(times))}..{_iso(max(times))}, {len(times)} row(s) held)"
        say(f"  funding {symbol}: +{written[symbol]}{span}")
    return written


# --- the count (no request) ---------------------------------------------------------------------------------------

def _sha(lines: list[bytes]) -> str:
    return hashlib.sha256(b"".join(lines)).hexdigest()


def count_symbol(path: Path, *, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """What the registration reports for one file. Reads the times and the bytes; no value leaves this function."""
    if not path.exists():
        return {"asked": False}
    lines = path.read_bytes().splitlines(keepends=True)
    times = [int(json.loads(line)["time"]) for line in lines]
    out: dict[str, Any] = {"asked": True, "rows": len(times), "sha256": _sha(lines)}
    if previous and previous.get("asked"):
        # Appending is the only write this script makes: the earlier count's rows must still be the first rows.
        kept = int(previous.get("rows", 0))
        out["earlier_rows_unchanged"] = len(lines) >= kept and _sha(lines[:kept]) == previous.get("sha256")
    if times:
        hours = sorted({t // HOUR_MS for t in times})
        gaps = [b - a - 1 for a, b in zip(hours, hours[1:])]
        out.update(first_ms=min(times), last_ms=max(times), hours=len(hours),
                   missing_hours=hours[-1] - hours[0] + 1 - len(hours), largest_gap_hours=max(gaps, default=0),
                   rows_beyond_one_an_hour=len(times) - len(hours))
    return out


def counts_path(cache: Path) -> Path:
    return cache / "hyperliquid" / "funding" / "COUNTS.jsonl"


def count(cache: Path, *, symbols: Iterable[str] = SYMBOLS, say: Callable[[str], None] = print) -> dict[str, Any]:
    """Print the registered table and append it to ``COUNTS.jsonl``. Makes no request."""
    log = counts_path(cache)
    earlier = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()] \
        if log.exists() else []
    previous = earlier[-1]["symbols"] if earlier else {}
    table = {symbol: count_symbol(funding_path(cache, symbol), previous=previous.get(symbol)) for symbol in symbols}
    asked = {s: c for s, c in table.items() if c["asked"]}
    with_rows = {s: c for s, c in asked.items() if c["rows"]}
    combined = hashlib.sha256("\n".join(f"{s} {c['sha256']}" for s, c in sorted(asked.items())).encode()).hexdigest()
    changed = sorted(s for s, c in asked.items() if c.get("earlier_rows_unchanged") is False)
    record = {"counted_at": timeutil.utc_now_iso(), "span_start": _iso(SPAN_START_MS), "symbols": table,
              "combined_sha256": combined, "earlier_rows_changed": changed}
    say("symbol rows first last hours missing_hours largest_gap_hours rows_beyond_one_an_hour sha256")
    for symbol, c in table.items():
        if not c["asked"]:
            say(f"{symbol} not-asked")
        elif not c["rows"]:
            say(f"{symbol} 0 - - 0 0 0 0 {c['sha256'][:16]}")
        else:
            say(f"{symbol} {c['rows']} {_iso(c['first_ms'])} {_iso(c['last_ms'])} {c['hours']} {c['missing_hours']} "
                f"{c['largest_gap_hours']} {c['rows_beyond_one_an_hour']} {c['sha256'][:16]}")
    say(f"pooled: {len(table)} symbol(s), {len(asked)} asked, {len(with_rows)} with rows, "
        f"{sum(c['rows'] for c in asked.values())} row(s), "
        f"{sum(c['missing_hours'] for c in with_rows.values())} missing hour(s)")
    if with_rows:
        say(f"pooled span: {_iso(min(c['first_ms'] for c in with_rows.values()))}.."
            f"{_iso(max(c['last_ms'] for c in with_rows.values()))}")
    say(f"earlier rows changed since the last count: {', '.join(changed) if changed else 'none'}"
        f" ({len(earlier)} earlier count(s))")
    say(f"combined sha256: {combined}")
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")
    return record


def main(argv: list[str] | None = None, *, pace: Pace | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fetch_hyperliquid_funding", description=__doc__.splitlines()[0])
    parser.add_argument("--cache", default=str(Path.home() / "research" / "cache"))
    parser.add_argument("--symbol", action="append", dest="symbols", default=None,
                        help="repeatable; default all 133. A symbol outside the fixed list is refused")
    parser.add_argument("--skip", action="append", dest="skipped", default=None,
                        help="repeatable; a listed symbol this run does not ask (one the venue answers with an error)")
    parser.add_argument("--count", action="store_true",
                        help="make no request: print the registered count of what is held and append it to COUNTS.jsonl")
    args = parser.parse_args(argv)
    refused = [s for s in (args.symbols or []) + (args.skipped or []) if s not in SYMBOLS]
    if refused:
        print(f"refused symbol(s): {', '.join(refused)}; this read is fixed to {len(SYMBOLS)} names", file=sys.stderr)
        return 2
    cache = Path(args.cache)
    if args.count:
        if args.symbols or args.skipped:
            print("--count always covers every listed symbol; it takes no --symbol or --skip", file=sys.stderr)
            return 2
        count(cache)
        return 0
    pace = pace or Pace()
    skipped = set(args.skipped or [])
    symbols = [s for s in (args.symbols or SYMBOLS) if s not in skipped]
    try:
        written = run(pace, cache, symbols=symbols, now_ms=int(pace.clock() * 1000))
    except Stop as exc:
        print(f"stopped after {pace.requests} request(s), largest answer {pace.largest_page} row(s): {exc}",
              file=sys.stderr)
        return 3
    print(f"done: {pace.requests} request(s), {sum(written.values())} row(s) written, {len(symbols)} symbol(s) asked, "
          f"{len(skipped)} skipped, largest answer {pace.largest_page} row(s), "
          f"{int(pace.held_s)} s held for the candle archive")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
