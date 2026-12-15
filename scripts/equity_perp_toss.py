#!/usr/bin/env python3
"""The equity-perp gap book's Toss-side research runs — one entry, Thomas's terminal only.

CLAUDE.md names this script as the one way Toss information reaches Claude besides the holdings
surfaces: a registered research summary. Every run is registered in ``docs/history/`` before it is
run. This file carries the first run, the **bar count**
(``docs/history/2026-12-13-equity-perp-toss-research.md``); the pull, the door and the return read
are added here by later PRs, each with its own registration. The pull's pieces, the door's arithmetic and the
return reading sit below as drafts that no run calls yet.

**Who runs it.** Thomas, in the container that holds the Toss key. Claude never runs it and never
reads anything it writes to the terminal. The merged copy is fed on standard input, so no deploy is
needed (the registration has the full command, with the check of this file's id)::

    git show origin/main:scripts/equity_perp_toss.py | docker exec -i -w /app thomas-scheduler-maint python - count

That is a **preflight**: it reads the schedule and the gate, asks Toss for nothing and issues no
token. ``count --run`` is the one form that calls Toss.

**What the count asks Toss.** The feed's two existing reads and nothing else: stock info for the
91 names at once, then the newest 200 daily bars of each name. 92 requests, or 183 when the batch
is refused with 404 ``stock-not-found`` and each name is asked on its own. No account request, no
price request, no calendar, no minute bar, and nothing under the holdings state is read. It writes
no file.

**It shares the holdings lane's token.** Toss keeps one valid token per client, so issuing one here
revokes the lane's, and the order path borrows that token. Three rules follow, and the script holds
each one itself:

- It refuses to start outside the weekend window, inside the factory window, while a holdings fire
  is in flight or when the next one is near. Every refusal comes before the token is requested.
- It issues **one** token. A second issue is refused in this process, so a 401 after the lane took
  the token back stops the run instead of taking it again.
- Only 404 ``stock-not-found`` means "this name is absent". Every other refusal, a transport
  failure or a spent time budget stops the run. Nothing is retried.

**What leaves.** Standard output is the summary: six cells. A cell that counts names prints
``<=7``, the number (8..83) or ``>=84``, so a count of 0 or 91 never tells which names. A stopped
run prints the stop's name and no cell. Standard error is for Thomas's terminal only: exact counts
and one line a name (dates and counts; a price is never read). The handed command must keep the two
streams apart, so never run it with ``-t``.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import math
import random
import statistics
import sys
import tarfile
import time
from collections import Counter
from typing import Any, BinaryIO, Callable, Mapping, Sequence

from runtime.mvp_runtime import scheduler, timeutil
from runtime.mvp_runtime.errors import SafetyGateBlocked, ToolBlocked, ToolError
from runtime.mvp_runtime.holdings import toss_account
from runtime.mvp_runtime.store import LedgerStore

# The cross-section fixed on 2026-12-11: the deployer's documented US common stocks and ADS (71) and
# US-listed ETFs (20). Perp symbols, as the candle archive names them.
STOCKS = (
    "AAOI AAPL AMAT AMD AMZN ANT ARM ASML AVGO BIRD BOT CBRS COIN COST CRWD CRWV DKNG EBAY GOOGL HOOD "
    "INTC IREN LITE LRCX META MRNA MRVL MSFT MSTR MU NBIS NFLX NVDA PLTR PURRDAT QCOM QNT RIVN RKLB "
    "SHAZ SKHY SNDK SPCX TSLA TTWO TWST USAR WDC ZM "
    "BABA BB BE BMNR BX CRCL CVX DELL GEV GLW GME HIMS IBM ICE LLY NET NOK NOW ORCL RDDT TSM UMC"
).split()
ETFS = "EWJ EWT EWY EWZ KORU KSTR SOXL SOXS URNM XBI XLE DRAM LYTE MAGS SNXX MUU NCLD SMH TLT TQQQ".split()
SYMBOLS = tuple(STOCKS + ETFS)
# Perp symbol -> cash ticker where the deployer's page names a different one. Every other name is itself.
CASH_TICKER = {"PURRDAT": "PURR"}

# The last US regular session before the registration day (2026-12-13, a Sunday). Daily bars of later
# trading days are dropped, so the count means the same thing whichever weekend it is run on.
END_DATE = "2026-12-11"
BARS = 200
MASK_BELOW = 7

PACE_SECONDS = 0.5                 # two requests a second; the candle group's documented limit is twenty
REQUEST_TIMEOUT_SECONDS = 10
RUN_BUDGET_SECONDS = 300           # 183 requests take 92 s at the pace; a slow run stops here
QUIET_BEFORE_FIRE_SECONDS = 300    # ...and the budget must end this long before the next holdings fire
IN_FLIGHT_SECONDS = 900            # a `started` older than this with no terminal is a dead run
EVENTS_TAIL = 400
# Both markets closed, in UTC: Saturday 02:00 (after the US Friday after-hours) to Sunday 20:00 (before the
# Korean Monday pre-market and the US Sunday-evening session).
WEEKEND_OPENS = (5, 2)             # (weekday, hour): Saturday 02:00
WEEKEND_CLOSES = (6, 20)           # Sunday 20:00
FACTORY_WINDOW = ((7, 30), (9, 0))  # the factory's fires share this container

US_MARKETS = frozenset({"NYSE", "NASDAQ", "AMEX", "US_ETC"})
PLAIN_TYPES = frozenset({"STOCK", "FOREIGN_STOCK", "DEPOSITARY_RECEIPT", "ETF", "FOREIGN_ETF"})
ABSENT_STATUS, ABSENT_CODE = 404, "stock-not-found"

EXIT_OK, EXIT_USAGE, EXIT_REFUSED, EXIT_STOPPED = 0, 2, 3, 4


class Stopped(Exception):
    """The run stops here. ``name`` is all the summary says; ``detail`` goes to the terminal."""

    def __init__(self, name: str, detail: str = "") -> None:
        super().__init__(name)
        self.name = name
        self.detail = detail


def cash_ticker(symbol: str) -> str:
    return CASH_TICKER.get(symbol, symbol)


def mask(count: int, total: int = len(SYMBOLS)) -> str:
    """A name count as it may leave: both ends hidden, so neither 0 nor ``total`` is ever printed."""
    if count <= MASK_BELOW:
        return f"<={MASK_BELOW}"
    if total - count <= MASK_BELOW:
        return f">={total - MASK_BELOW}"
    return str(count)


# -- the refusals: all of them before any token ----------------------------------------------------------


def _weekend_window(now: str) -> bool:
    at = timeutil.parse_iso(now)
    spot = (at.weekday(), at.hour)
    return WEEKEND_OPENS <= spot < WEEKEND_CLOSES


def _factory_window(now: str) -> bool:
    at = timeutil.parse_iso(now)
    return FACTORY_WINDOW[0] <= (at.hour, at.minute) < FACTORY_WINDOW[1]


def _seconds_between(earlier: str, later: str) -> float:
    return (timeutil.parse_iso(later) - timeutil.parse_iso(earlier)).total_seconds()


def read_schedule() -> tuple[list[Any], list[dict[str, Any]]]:
    """The schedule rows and the newest scheduler events, from this container's own state. Read-only."""
    return scheduler.ScheduleStore.default().list(), LedgerStore.default().read_scheduler_events_tail(EVENTS_TAIL)


def refusals(now: str, *, feed: Any,
             schedule: Callable[[], tuple[list[Any], list[dict[str, Any]]]]) -> tuple[list[str], int | None]:
    """Why the run may not start now (empty means it may), and the seconds to the next holdings fire as
    read from the schedule. Nothing here touches the network or writes a file."""
    out: list[str] = []
    if not isinstance(feed, toss_account.TossHoldingsFeed):
        out.append("NOT_CONFIGURED")
    elif not all(callable(getattr(feed, name, None)) for name in ("stock_info", "daily_candles", "_issue_token")):
        out.append("FEED_SHAPE_UNEXPECTED")
    if not _weekend_window(now):
        out.append("NOT_WEEKEND_WINDOW")
    if _factory_window(now):
        out.append("FACTORY_WINDOW")
    try:
        rows, events = schedule()
        in_flight = [e for e in scheduler.find_abandoned_runs(events)
                     if e.get("kind") == scheduler.KIND_HOLDINGS
                     and _seconds_between(str(e.get("created_at")), now) < IN_FLIGHT_SECONDS]
        due = [_seconds_between(now, row.next_run_at) for row in rows
               if row.enabled and row.kind == scheduler.KIND_HOLDINGS]
    except Exception:  # noqa: BLE001 - a schedule this cannot read is never a pass
        return out + ["SCHEDULE_UNREADABLE"], None
    if not due:
        # The gate is open, so the lane's hourly fire must be on the schedule. Not finding it means this
        # is not the live state (a wrong root reads as an empty schedule), which is no reason to go on.
        return out + ["NO_HOLDINGS_SCHEDULE"], None
    if in_flight:
        out.append("HOLDINGS_FIRE_IN_FLIGHT")
    if min(due) < RUN_BUDGET_SECONDS + QUIET_BEFORE_FIRE_SECONDS:
        out.append("HOLDINGS_FIRE_SOON")
    return out, int(min(due))


# -- the one token ------------------------------------------------------------------------------------


def refuse_reissue(feed: Any) -> None:
    """Let ``feed`` issue one token and refuse every later issue in this process.

    The feed reissues by itself on a 401 that names the token, which is right for the lane and wrong
    here: this run is the second issuer, and taking the token back would start a fight with the lane
    and the order path. The feed's own gate check on every request is untouched."""
    issue = feed._issue_token
    issued: list[bool] = []

    def once(*, timeout_seconds: int) -> str:
        if issued:
            raise ToolError("TOKEN_REISSUE_REFUSED", "a second token was needed; this run issues one")
        issued.append(True)
        return issue(timeout_seconds=timeout_seconds)

    feed._issue_token = once


# -- the count ----------------------------------------------------------------------------------------


class _Reader:
    """Paces the reads, counts them, holds the budget, and turns every failure but "absent" into a stop."""

    def __init__(self, feed: Any, *, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        self._feed = feed
        self._clock = clock
        self._sleep = sleep
        self._started = clock()
        self.requests = 0

    def elapsed(self) -> float:
        return self._clock() - self._started

    def read(self, what: str, call: Callable[[], Any]) -> Any | None:
        """One request. ``None`` means Toss said the name is absent."""
        if self.elapsed() >= RUN_BUDGET_SECONDS:
            raise Stopped("RUN_BUDGET_SPENT", f"before request {self.requests + 1} ({what})")
        if self.requests:
            self._sleep(PACE_SECONDS)
        self.requests += 1
        try:
            return call()
        except (ToolError, ToolBlocked, SafetyGateBlocked) as exc:
            status, code = getattr(exc, "status", None), getattr(exc, "code", "")
            if status == ABSENT_STATUS and code == ABSENT_CODE:
                return None
            name = exc.reason_code if status is None else f"{exc.reason_code}_{status}"
            raise Stopped(name, f"request {self.requests} ({what}): HTTP {status}, code {code or '?'}") from None


def _trading_day(candle: dict[str, Any], what: str) -> str:
    """The US trading day of a daily bar: Toss stamps it at New York midnight, written in Korean time,
    so its UTC date is the trading day in both halves of the year. Only the date is read."""
    try:
        return timeutil.format_iso(timeutil.parse_iso(str(candle.get("timestamp"))))[:10]
    except ValueError:
        raise Stopped("MALFORMED_CANDLE_TIMESTAMP", what) from None


def count(feed: Any, *, clock: Callable[[], float] = time.monotonic,
          sleep: Callable[[float], None] = time.sleep) -> tuple[list[str], list[str]]:
    """Run the count. Returns (summary lines, terminal lines). Raises :class:`Stopped`."""
    reader = _Reader(feed, clock=clock, sleep=sleep)
    tickers = [cash_ticker(symbol) for symbol in SYMBOLS]

    batch = reader.read("stock info, all names",
                        lambda: feed.stock_info(tickers, timeout_seconds=REQUEST_TIMEOUT_SECONDS))
    if batch is None:                                    # the batch was refused as a whole: ask name by name
        batch = []
        for ticker in tickers:
            batch += reader.read(f"stock info {ticker}", lambda t=ticker: feed.stock_info(
                [t], timeout_seconds=REQUEST_TIMEOUT_SECONDS)) or []
    info = {str(row.get("symbol")): row for row in batch}

    received: dict[str, int] = {}
    newest: dict[str, str] = {}
    for ticker in tickers:                               # every name, found or not: the request count tells nothing
        candles = reader.read(f"daily bars {ticker}", lambda t=ticker: feed.daily_candles(
            t, count=BARS, timeout_seconds=REQUEST_TIMEOUT_SECONDS)) or []
        received[ticker] = len(candles)
        kept = [day for day in (_trading_day(c, f"daily bars {ticker}") for c in candles) if day <= END_DATE]
        if kept:
            newest[ticker] = max(kept)

    common = Counter(newest.values()).most_common(1)[0][0] if newest else None
    no_info = [t for t in tickers if t not in info]
    odd = [t for t in tickers if t in info and (
        info[t].get("market") not in US_MARKETS or info[t].get("status") != "ACTIVE"
        or info[t].get("securityType") not in PLAIN_TYPES)]
    no_bars = [t for t in tickers if t not in newest]
    short = [t for t in tickers if received[t] < BARS]
    stale = [t for t in tickers if t in newest and newest[t] != common]

    cells = (("cell1_no_stock_info", no_info), ("cell2_not_an_active_us_stock_or_etf", odd),
             ("cell3_no_daily_bar_through_end_date", no_bars), (f"cell4_fewer_than_{BARS}_daily_bars_received", short),
             ("cell5_newest_bar_date_differs", stale))
    go_on = mask(len(no_info)) == mask(0) and mask(len(no_bars)) == mask(0)
    summary = [f"{name}: {mask(len(names))}" for name, names in cells]
    summary += [f"cell6_requests: {reader.requests}",
                f"cell6_elapsed_seconds_rounded_up_to_10: {int(math.ceil(reader.elapsed() / 10.0) * 10)}",
                f"next: {'DOOR_REGISTRATION' if go_on else 'TELL_THOMAS_FIRST'}"]

    terminal = ["TERMINAL ONLY - never a chat, a model prompt or a channel",
                "exact: " + "  ".join(f"{name}={len(names)}" for name, names in cells)]
    for symbol, ticker in zip(SYMBOLS, tickers):
        row = info.get(ticker)
        flags = [label for label, names in (("NO_INFO", no_info), ("ODD", odd), ("NO_BARS", no_bars),
                                            ("SHORT", short), ("STALE", stale)) if ticker in names]
        about = "absent" if row is None else f"{row.get('market')}/{row.get('securityType')}/{row.get('status')}"
        terminal.append(f"{symbol:8} {ticker:8} info={about:40} bars={received[ticker]:3} "
                        f"newest={newest.get(ticker, '-'):10} {' '.join(flags)}")
    return summary, terminal


# -- the pull's pieces: a draft, wired to no run ------------------------------------------------------------
#
# Written before the bar count so the door's PR starts from tested pieces. "loop §N" below is a section of
# `docs/proposals/STRATEGY_DISCOVERY_LOOP_V0.1.md` on the research record's branch (PR #1474, kept unmerged). No entry calls them:
# `main` knows only `count`. What the record leaves open stays open here (§371.1, §373.3, §374.1): the
# pace, a run's length, how a run starts, the end date, which session points the door reads, the
# `adjusted` value, how a request is sent, the bundle's form and which hash it is checked against. Each is
# an argument, never a constant, so the door's registration fixes it where it can be seen.

MINUTE_PAGE = 200                   # the candle request's documented maximum

# The US regular-session calendar the door's reads can reach: the 30 sessions before the 1-hour book's first
# bar (2026-01-08) start 2025-11-24 (loop §379.5), and the pull ends in 2026. 2026 is as NYSE's and Nasdaq's public
# holiday pages listed it on 2026-12-14 and 2026-12-15, and Cboe's 2026 equities table names the same days
# (loop §372.3, §383.2, §384). The 2025 tail is from ICE's 2024 release of the 2025–2027 calendar (loop
# §383.2); Cboe's page does not carry 2025. A draft: the door's registration reads the pages again and fixes
# the list. A day outside the held span stops.
CALENDAR_SPAN = ("2025-11-24", "2026-12-31")
HOLIDAYS = frozenset({"2025-11-27", "2025-12-25",
                      "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
                      "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25"})
EARLY_CLOSES = {"2025-11-28": (13, 0), "2025-12-24": (13, 0),
                "2026-11-27": (13, 0), "2026-12-24": (13, 0)}    # New York time
REGULAR_OPEN, REGULAR_CLOSE = (9, 30), (16, 0)                          # New York time
# New York's clock as fixed offsets, because no tzdata is assumed in the container: daylight time ran from
# Sunday 2026-03-08 to Sunday 2026-11-01 and ended on Sunday 2025-11-02 (checked against the host's tzdata on
# 2026-12-14 and 2026-12-15), so a trading day inside the 2026 span is UTC-4 and any other held day UTC-5.
DAYLIGHT_2026 = ("2026-03-08", "2026-11-01")

# A funding file larger than this is no fetch's file: the largest held on 2026-12-14 was under 1 MB. The
# value is a draft, chosen here.
FUNDING_FILE_MAX_BYTES = 8_000_000


def _new_york(date: datetime.date) -> datetime.timezone:
    start, end = (datetime.date.fromisoformat(day) for day in DAYLIGHT_2026)
    return datetime.timezone(datetime.timedelta(hours=-4 if start <= date < end else -5))


def regular_session(day: str) -> tuple[datetime.datetime, datetime.datetime] | None:
    """A US trading day's regular session as (open, close) in UTC, or ``None`` on a weekend or a holiday. A day
    outside ``CALENDAR_SPAN`` stops: the calendar holds nothing else."""
    date = datetime.date.fromisoformat(day)
    if not CALENDAR_SPAN[0] <= date.isoformat() <= CALENDAR_SPAN[1]:
        raise Stopped("CALENDAR_DAY_NOT_HELD", day)
    if date.weekday() >= 5 or day in HOLIDAYS:
        return None
    zone = _new_york(date)

    def at(hour_minute: tuple[int, int]) -> datetime.datetime:
        return datetime.datetime(date.year, date.month, date.day, *hour_minute, tzinfo=zone).astimezone(
            datetime.timezone.utc)

    return at(REGULAR_OPEN), at(EARLY_CLOSES.get(day, REGULAR_CLOSE))


def hour_ends(day: str) -> list[datetime.datetime]:
    """Every whole UTC hour T with open < T <= close in the day's regular session: the end times of the
    perp's hourly bars that end inside it. Which of them the door reads is the registration's (§330.1)."""
    session = regular_session(day)
    if session is None:
        return []
    opens, closes = session
    point = opens.replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)
    out = []
    while point <= closes:
        out.append(point)
        point += datetime.timedelta(hours=1)
    return out


def bar_time(candle: Any, what: str) -> datetime.datetime:
    """A minute bar's time in UTC. Toss stamps a minute bar at its END: it holds the trades of
    [time - 1 minute, time) (loop §372.1). A time without an offset stops: which clock a US bar is written
    in is not documented."""
    raw = candle.get("timestamp") if isinstance(candle, dict) else None
    try:
        at = datetime.datetime.fromisoformat(str(raw))
    except ValueError:
        raise Stopped("MALFORMED_CANDLE_TIMESTAMP", what) from None
    if at.utcoffset() is None:
        raise Stopped("TIMESTAMP_WITHOUT_OFFSET", what)
    return at.astimezone(datetime.timezone.utc)


def minute_params(symbol: str, before: str, *, adjusted: bool) -> dict[str, str]:
    """One minute-bar page's query. ``adjusted`` has no default: Toss's default is the adjusted price, and the
    value is the registration's (loop §370.1, §372.1). Across a split the two reads pull opposite ways (loop
    §387): adjusted minute bars set against the perp's raw price make every gap before the split ratio − 1, so
    the gaps want unadjusted bars, while the daily closes for vol and beta want adjusted ones."""
    return {"symbol": symbol, "interval": "1m", "count": str(MINUTE_PAGE), "before": before,
            "adjusted": "true" if adjusted else "false"}


def session_minute_bars(ask: Callable[[str], Any], *, opens: datetime.datetime, closes: datetime.datetime,
                        what: str) -> list[dict[str, Any]] | None:
    """Page one session's minute bars back from its close, ``MINUTE_PAGE`` at a time (loop §371.1).

    ``ask(before)`` sends one candle request with that ``before`` and returns its result, or ``None`` when
    Toss says the name is absent; how it is sent and at what pace is the caller's. Returns the bars with
    open < time <= close, newest first, each time once, or ``None`` for an absent name.

    ``before`` is inclusive and Toss's example ``nextBefore`` is the oldest bar's own time, so a page may
    begin with the bar the last one ended on: a time already seen is dropped. A page out of order, a bar
    after ``before``, a ``nextBefore`` that does not move back, or a page with nothing new stops the run
    instead of asking again. "Absent" is read on the first page only: a later ``None`` stops.

    The close's own bar holds the last regular minute, [close - 1 minute, close). By the documented
    interval a print stamped exactly at the close falls in the next bar, which is dropped here (my reading
    of the model's text; what Toss returns is not known until it is called)."""
    seen: dict[datetime.datetime, dict[str, Any]] = {}
    before = closes
    while True:
        page = ask(before.isoformat())
        if page is None:
            if seen or before != closes:
                raise Stopped("ABSENT_AFTER_FIRST_PAGE", what)
            return None
        candles = page.get("candles") if isinstance(page, dict) else None
        if not isinstance(candles, list) or not all(isinstance(c, dict) for c in candles):
            raise Stopped("MALFORMED_CANDLE_PAGE", what)
        times = [bar_time(c, what) for c in candles]
        if any(newer <= older for newer, older in zip(times, times[1:])):
            raise Stopped("CANDLES_NOT_NEWEST_FIRST", what)
        if times and times[0] > before:
            raise Stopped("CANDLE_AFTER_BEFORE", what)
        fresh = [(t, c) for t, c in zip(times, candles) if t not in seen]
        seen.update(fresh)
        following = page.get("nextBefore")
        if not times or times[-1] <= opens or following is None:
            break
        if not fresh:
            raise Stopped("PAGE_DID_NOT_ADVANCE", what)
        upper = bar_time({"timestamp": following}, what)
        if not upper < before:
            raise Stopped("NEXT_BEFORE_DID_NOT_MOVE_BACK", what)
        before = upper
    return [seen[t] for t in sorted(seen, reverse=True) if opens < t <= closes]


def point_bars(bars: list[dict[str, Any]], points: list[datetime.datetime],
               what: str) -> dict[datetime.datetime, dict[str, Any]]:
    """Of a session's bars, the one stamped exactly at each point T: the minute that ends at T, so nothing
    after T is seen (loop §372.1). A point whose minute had no trade has no bar, and is left out."""
    wanted = set(points)
    return {t: bar for t, bar in ((bar_time(bar, what), bar) for bar in bars) if t in wanted}


def funding_file(symbol: str) -> str:
    """The research fetch's file name for a venue symbol: ``xyz:AAPL`` -> ``xyz__AAPL.jsonl``."""
    return symbol.replace(":", "__") + ".jsonl"


def combined_funding_hash(hashes: dict[str, str]) -> str:
    """The fetch's combined hash: every symbol it asked, sorted, one ``"<symbol> <sha256>"`` line each."""
    return hashlib.sha256("\n".join(f"{s} {h}" for s, h in sorted(hashes.items())).encode()).hexdigest()


def read_funding_bundle(stream: BinaryIO, expected: dict[str, str], *,
                        combined: str | None = None) -> dict[str, bytes]:
    """The funding files from a tar stream, each checked before any is used (loop §374.1). A draft form.

    ``expected`` maps a venue symbol to its file's sha256, the hash the fetch's count records (the whole
    file's bytes). Each expected file must come once, nothing else may come, and each must match. The
    combined hash is checked only when given: the fetch makes it over every symbol it asked, so it holds
    only when ``expected`` is all of them. Which of the two the door checks is the registration's. Nothing
    is written to disk, and no value is read here."""
    by_name = {funding_file(symbol): symbol for symbol in expected}
    out: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=stream, mode="r|") as bundle:
            for member in bundle:
                name = member.name[2:] if member.name.startswith("./") else member.name
                symbol = by_name.get(name)
                if symbol is None:
                    raise Stopped("BUNDLE_UNEXPECTED_MEMBER", name)
                if not member.isfile():
                    raise Stopped("BUNDLE_MEMBER_NOT_A_FILE", name)
                if symbol in out:
                    raise Stopped("BUNDLE_DUPLICATE_MEMBER", name)
                if member.size > FUNDING_FILE_MAX_BYTES:
                    raise Stopped("BUNDLE_MEMBER_TOO_LARGE", name)
                handle = bundle.extractfile(member)
                body = handle.read() if handle is not None else b""
                if hashlib.sha256(body).hexdigest() != expected[symbol]:
                    raise Stopped("BUNDLE_HASH_MISMATCH", name)
                out[symbol] = body
    except tarfile.TarError:
        raise Stopped("BUNDLE_UNREADABLE") from None
    missing = sorted(set(expected) - set(out))
    if missing:
        raise Stopped("BUNDLE_MEMBER_MISSING", " ".join(missing))
    if combined is not None and combined_funding_hash(expected) != combined:
        raise Stopped("BUNDLE_COMBINED_HASH_MISMATCH")
    return out


# -- the door's arithmetic: a draft, wired to no run --------------------------------------------------------
#
# Written before the bar count on Thomas's word (2026-12-14, "예, 문 셈 짜기"), so the door's PR starts from
# tested arithmetic. Pure functions over data handed in: no file, no Toss, no venue, no clock. "§N" is a section
# of the research record's loop document (PR #1474, kept unmerged). Every number fixed there is a constant below
# with its section; what the record leaves to the registration is an argument without a default, or is named in
# the function's docstring as the record's draft. The door reads no perp return: it ranks gaps, compares a gap
# with a later gap, and sizes the book from the cash side's daily closes. What leaves it is pooled numbers only.

DOOR_MIN_NAMES = 8                  # names a point needs to be ranked or counted (§337.2, §339.1)
PERSISTENCE_LAGS = (1, 5, 20)       # sessions between the two points compared (§337.3)
PERSISTENCE_LINE = 0.5              # step 1: p1 below this stops; steps 2 and 3 compare p20/p1 and p5/p1 with it
SIDE_CAP = 0.4                      # the most of one side a name may carry (§339.1)
VOL_WINDOW, VOL_MIN_RETURNS = 30, 20  # sessions of cash daily returns, and the fewest that give a value (§340.4)
GAP_LINE = 2 * 0.00189              # two round trips at 18.9 bp: 37.8 bp (§350.4, §351.1)
GAP_SHARE_FLOOR = 0.5               # the share of counted points whose next-point gap spread clears the line
TAU = 0.00945                       # the size rule's target, a session day on the gross of 2 (§352.1)
UNIT_COST = 0.000946                # one unit of trade, 9.46 bp (§354.1)
JUMP_MULTIPLE = 3                   # a cash day beyond this many of its 30-session volatility (§357.4)
CELL_MIN_NAMES, CELL_MIN_SESSIONS = 8, 15   # a cell shows a value only over this many names and sessions
DOOR_MIN_SESSIONS = 60              # the door's lines read only when their counted points span this many sessions
TURNOVER_BAND, TURNOVER_CONTROLS = (0.8, 1.25), 20  # the book's turnover over its controls' mean (§354.4)


def rank_corr(pairs: Sequence[tuple[float, float]]) -> float | None:
    """Spearman's rank correlation with average ranks for ties; ``None`` with no spread on a side. The same
    arithmetic as the record's ``signal_lab.rank_correlation`` (a test holds them equal)."""
    def ranks(values: list[float]) -> list[float]:
        order = sorted(range(len(values)), key=lambda i: values[i])
        out, i = [0.0] * len(values), 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
                j += 1
            for k in range(i, j + 1):
                out[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return out

    a, b = ranks([p[0] for p in pairs]), ranks([p[1] for p in pairs])
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    if va == 0 or vb == 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def persistence(points: Sequence[tuple[str, str]], gaps: Sequence[Mapping[str, float]],
                sessions: Sequence[str], lag: int) -> dict[str, Any]:
    """The gap ranks' persistence at ``lag`` sessions (§337.3): each point against the point at the same New
    York clock ``lag`` sessions later, over the names present at both, averaged over every pair with at least
    :data:`DOOR_MIN_NAMES` such names. ``points`` are ``(session, "HH:MM")`` in time order and ``gaps[i]`` holds
    the names present at point i (§334.2) with their gap. ``sessions`` is every trading session in order."""
    at = {point: i for i, point in enumerate(points)}
    order = {session: k for k, session in enumerate(sessions)}
    values, short, flat, spans = [], 0, 0, set()
    for i, (session, clock) in enumerate(points):
        k = order[session] + lag
        j = at.get((sessions[k], clock)) if k < len(sessions) else None
        if j is None:
            continue
        common = sorted(set(gaps[i]) & set(gaps[j]))
        if len(common) < DOOR_MIN_NAMES:
            short += 1
            continue
        value = rank_corr([(gaps[i][s], gaps[j][s]) for s in common])
        if value is None:
            flat += 1
            continue
        values.append(value)
        spans.add(session)
    return {"value": sum(values) / len(values) if values else None, "counted": len(values),
            "short": short, "flat": flat, "sessions": len(spans)}


def intraday_persistence(points: Sequence[tuple[str, str]], gaps: Sequence[Mapping[str, float]],
                         lag: int) -> dict[str, Any]:
    """The persistence ``lag`` points later in the same session (§337.3: shown on every run beside the three
    lags, never used to choose the period). Same names floor as :func:`persistence`."""
    values = []
    for i, (session, _clock) in enumerate(points):
        j = i + lag
        if j >= len(points) or points[j][0] != session:
            continue
        common = sorted(set(gaps[i]) & set(gaps[j]))
        if len(common) >= DOOR_MIN_NAMES:
            value = rank_corr([(gaps[i][s], gaps[j][s]) for s in common])
            if value is not None:
                values.append(value)
    return {"value": sum(values) / len(values) if values else None, "counted": len(values)}


def period_rule(p1: float | None, p5: float | None, p20: float | None) -> str:
    """The frozen rule (§337.3, §338.1), top to bottom. Step 1 is read on p1 itself, before any division."""
    if p1 is None or p5 is None or p20 is None:
        return "STOP_UNCOUNTABLE"
    if p1 < PERSISTENCE_LINE:
        return "STOP_P1"
    if p20 / p1 >= PERSISTENCE_LINE:
        return "STOP_STANDING"
    return "WEEKLY" if p5 / p1 >= PERSISTENCE_LINE else "DAILY"


def session_returns(closes: Mapping[str, float], sessions: Sequence[str], upto: int) -> dict[str, float]:
    """Cash daily returns over the :data:`VOL_WINDOW` sessions that ended before ``sessions[upto]`` (the
    session a point is in has not ended, §343.3). A return needs both closes."""
    out = {}
    for k in range(max(1, upto - VOL_WINDOW), upto):
        before, now = closes.get(sessions[k - 1]), closes.get(sessions[k])
        if before and now is not None:
            out[sessions[k]] = now / before - 1
    return out


def volatility(returns: Mapping[str, float]) -> float | None:
    """The record's form: sample standard deviation, none under :data:`VOL_MIN_RETURNS` returns."""
    values = list(returns.values())
    return statistics.stdev(values) if len(values) >= VOL_MIN_RETURNS else None


def beta(own: Mapping[str, float], reference: Mapping[str, float]) -> float | None:
    """The record's form: population covariance over the reference's population variance, same-session pairs,
    none under :data:`VOL_MIN_RETURNS` pairs (§340.2, §340.4)."""
    days = sorted(set(own) & set(reference))
    if len(days) < VOL_MIN_RETURNS:
        return None
    x, y = [own[d] for d in days], [reference[d] for d in days]
    var = statistics.pvariance(y)
    return None if var == 0 else statistics.covariance(x, y) * (len(y) - 1) / len(y) / var


def capped(scores: Mapping[str, float], cap: float) -> dict[str, float]:
    """Shares in proportion to ``scores``, none above ``cap``, the excess spread over the rest; equal shares when
    the side is too small for the cap to be met. The record's ``strategy_ladder._capped`` with the cap as an
    argument (a test holds them equal at the record's 0.10)."""
    if not scores:
        return {}
    if len(scores) * cap < 1:
        return dict.fromkeys(scores, 1 / len(scores))
    fixed: dict[str, float] = {}
    free = dict(scores)
    while True:
        room = 1 - cap * len(fixed)
        total = sum(free.values())
        over = [s for s, v in free.items() if v / total * room > cap + 1e-12]
        if not over:
            return {**dict.fromkeys(fixed, cap), **{s: v / total * room for s, v in free.items()}}
        for s in over:
            fixed[s] = free.pop(s)


def side_weights(scores: Mapping[str, float], vols: Mapping[str, float | None],
                 betas: Mapping[str, float | None], *, middle_name: str) -> dict[str, float] | None:
    """The book at one point (§339.1): split at the middle rank, sell the high side and buy the low side, each
    side's shares the inverse of volatility capped at :data:`SIDE_CAP`, summing to one. A name without a
    volatility or a beta is not held (§340.4). ``None`` under :data:`DOOR_MIN_NAMES` usable names: the book is
    not set again there and holds what it held (§339.1).

    Ties rank by symbol, as the record's books do. ``middle_name`` is the registration's: with an odd count
    the middle name is ``"out"`` (the record's books), or joins the ``"long"`` or the ``"short"`` side."""
    if middle_name not in ("out", "long", "short"):
        raise ValueError(f"middle_name: {middle_name!r}")
    usable = {s: v for s, v in scores.items() if vols.get(s) and betas.get(s) is not None}
    if len(usable) < DOOR_MIN_NAMES:
        return None
    order = sorted(usable, key=lambda s: (usable[s], s))
    middle = (len(order) + 1) / 2
    longs, shorts = [], []
    for position, s in enumerate(order, start=1):
        if position < middle or (position == middle and middle_name == "long"):
            longs.append(s)
        elif position > middle or middle_name == "short":
            shorts.append(s)
    long_w = capped({s: 1 / vols[s] for s in longs}, SIDE_CAP)  # type: ignore[operator]
    short_w = capped({s: 1 / vols[s] for s in shorts}, SIDE_CAP)  # type: ignore[operator]
    return {**long_w, **{s: -w for s, w in short_w.items()}}


def gap_spread(weights: Mapping[str, float], gaps: Mapping[str, float]) -> float | None:
    """The sold side's weighted mean gap minus the bought side's, over the names present in ``gaps``. A held
    name absent there is left out and its side scaled back to one (the record's draft, §350.4); a side left
    empty gives ``None``."""
    sides = []
    for sign in (-1, 1):
        held = {s: abs(w) for s, w in weights.items() if (w > 0) == (sign > 0) and s in gaps}
        total = sum(held.values())
        if not held or total == 0:
            return None
        sides.append(sum(w * gaps[s] for s, w in held.items()) / total)
    return sides[0] - sides[1]


def gap_line(points: Sequence[tuple[str, str]], gaps: Sequence[Mapping[str, float]],
             book_at: Callable[[int], dict[str, float] | None]) -> dict[str, Any]:
    """The door's gap line (§350.4, §351.1): at each point where the book can be set (``book_at(i)`` is not
    ``None``) and the same session has a next point, the gap spread of that book measured with the next point's
    gaps. The share of such points above :data:`GAP_LINE`, the same share on the point's own gaps (a fact),
    the count, and the share by month. A session's last point is not counted."""
    hits_next, hits_now, months, spans = [], [], {}, set()
    for i, (session, _clock) in enumerate(points):
        if i + 1 >= len(points) or points[i + 1][0] != session:
            continue
        book = book_at(i)
        if book is None:
            continue
        later = gap_spread(book, gaps[i + 1])
        if later is None:
            continue
        hits_next.append(later > GAP_LINE)
        now = gap_spread(book, gaps[i])
        if now is not None:
            hits_now.append(now > GAP_LINE)
        months.setdefault(session[:7], []).append((session, later > GAP_LINE))
        spans.add(session)

    def share(flags: list[bool]) -> float | None:
        return sum(flags) / len(flags) if flags else None

    by_month = {m: (share([f for _, f in rows]) if len({s for s, _ in rows}) >= CELL_MIN_SESSIONS else "FLOOR")
                for m, rows in sorted(months.items())}
    value = share(hits_next)
    return {"share": value, "share_on_own_point": share(hits_now), "counted": len(hits_next),
            "sessions": len(spans), "by_month": by_month,
            "stop": value is None or value < GAP_SHARE_FLOOR}


def book_sigma(weights: Mapping[str, float], hedge: float, returns: Mapping[str, Mapping[str, float]],
               reference: Mapping[str, float]) -> float | None:
    """σ_t (§343.3, §344.1): the daily standard deviation, on the gross of 2, of the book just set held over the
    window's sessions, names on their cash returns and the hedge (``hedge`` units of the reference ETF) on the
    reference's. A session counts only when every held name has a return there, and the reference too when the
    hedge is held (the record's draft); none under :data:`VOL_MIN_RETURNS` sessions."""
    days = set(reference) if hedge else None
    for s in weights:
        days = set(returns.get(s, {})) if days is None else days & set(returns.get(s, {}))
    pnl = [(sum(w * returns[s][d] for s, w in weights.items()) + hedge * reference.get(d, 0.0)) / 2
           for d in sorted(days or ())]
    return statistics.stdev(pnl) if len(pnl) >= VOL_MIN_RETURNS else None


def scale(sigma: float | None, previous: float, *, sigma_missing: str) -> float:
    """min(1, τ ÷ σ_t), never above 1 (§344.1). Without σ_t the registration's ``sigma_missing``: ``"hold"`` the
    previous scale (the record's draft) or ``"one"``."""
    if sigma is None:
        if sigma_missing not in ("hold", "one"):
            raise ValueError(f"sigma_missing: {sigma_missing!r}")
        return previous if sigma_missing == "hold" else 1.0
    return min(1.0, TAU / sigma) if sigma > 0 else 1.0


def control_scores(names: Sequence[str], rho: float, steps: int, *, seed: str, book: int) -> list[dict[str, float]]:
    """A control book's random scores (§354.4): each name its own stream, carried from one setting to the next
    as z' = ρz + √(1 − ρ²)ε. ``seed`` is the registration's text; a name and a book make one stream."""
    out: list[dict[str, float]] = [{} for _ in range(steps)]
    for name in names:
        rng = random.Random(hashlib.sha256(f"{seed}|{book}|{name}".encode()).digest())
        z = rng.gauss(0.0, 1.0)
        for k in range(steps):
            if k:
                z = rho * z + math.sqrt(max(0.0, 1 - rho * rho)) * rng.gauss(0.0, 1.0)
            out[k][name] = z
    return out


def turnover(books: Sequence[Mapping[str, float] | None]) -> float | None:
    """The mean, over settings after the first, of how much of the target weights changed (§354.4). A setting
    that holds (``None``) changes nothing."""
    changes, last = [], None
    for book in books:
        current = last if book is None else book
        if last is not None and current is not None:
            names = set(last) | set(current)
            changes.append(sum(abs(current.get(s, 0.0) - last.get(s, 0.0)) for s in names))
        last = current
    return sum(changes) / len(changes) if changes else None


def premium_rows(body: bytes) -> dict[int, float]:
    """``time`` -> ``premium`` from one funding file. The door reads these two fields and no other (§357.4):
    ``fundingRate`` is never parsed into a number here."""
    out = {}
    for line in body.decode("utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            out[int(row["time"])] = float(row["premium"])
    return out


def quartiles(values: Sequence[float]) -> list[float] | None:
    """The 25th, 50th and 75th percentiles (inclusive method)."""
    return statistics.quantiles(values, n=4, method="inclusive") if len(values) >= 2 else None


def floored(value: Any, names: int, sessions: int) -> Any:
    """A cell's value only over :data:`CELL_MIN_NAMES` names and :data:`CELL_MIN_SESSIONS` sessions (§357.4)."""
    return value if names >= CELL_MIN_NAMES and sessions >= CELL_MIN_SESSIONS else "FLOOR"


def decision_points(points: Sequence[tuple[str, str]], period: str, *, clock: str,
                    weekday: int | None) -> list[int]:
    """The points where the book is set: the point at ``clock`` (New York) every session (``"DAILY"``) or on
    sessions falling on ISO ``weekday`` (``"WEEKLY"``). Both are the registration's; a week whose day is a
    holiday is not set (held). A session whose ``clock`` is one of its last two points is not set either:
    the book sets at least two points before the last (§357.4)."""
    by_session: dict[str, list[int]] = {}
    for i, (session, _clock) in enumerate(points):
        by_session.setdefault(session, []).append(i)
    out = []
    for session, idx in by_session.items():
        if period == "WEEKLY" and datetime.date.fromisoformat(session).isoweekday() != weekday:
            continue
        mine = [i for i in idx if points[i][1] == clock]
        if mine and idx.index(mine[0]) <= len(idx) - 3:
            out.append(mine[0])
    return sorted(out)


def panel_window(sessions: Sequence[str], closes: Mapping[str, Mapping[str, float]],
                 reference: Mapping[str, float]) -> Callable[[int], tuple[Any, Any, Any, Any]]:
    """Session k's 30-session windows, cached: every name's cash returns, the reference's, and each name's
    volatility and beta. Each window ends before session k (:func:`session_returns`)."""
    cache: dict[int, tuple[Any, Any, Any, Any]] = {}

    def window(k: int) -> tuple[Any, Any, Any, Any]:
        if k not in cache:
            rets = {s: session_returns(c, sessions, k) for s, c in closes.items()}
            ref = session_returns(reference, sessions, k)
            cache[k] = (rets, ref, {s: volatility(r) for s, r in rets.items()},
                        {s: beta(r, ref) for s, r in rets.items()})
        return cache[k]
    return window


def book_settings(picks: Sequence[int], book_at: Callable[[int], dict[str, float] | None],
                  window: Callable[[int], tuple[Any, Any, Any, Any]], session_of: Callable[[int], int],
                  bridge: set[int], *, sigma_missing: str, sized: bool = True) -> list[dict[str, Any]]:
    """What each decision point sets, in order: the new book (or None when fewer than eight names are usable),
    the book held since, its leftover beta Σ weight × beta, whether its bridge is on (taken from the point the
    book was set, §340.1), the bridge −Σ weight × beta, σ_t and the scale (§344.1). ``set`` is whether a book
    was set there: where none is, what is held stays as it is (§339.1), and the scale and the bridge change
    only where a book is set (§344.1, §340.1). ``sized`` False holds the scale at one: the book without the
    size rule, a fact beside the judgment (§355.4)."""
    rows: list[dict[str, Any]] = []
    held: dict[str, float] | None = None
    hedge = exposure = 0.0
    bridged, size, sigma = False, 1.0, None
    for i in picks:
        book = book_at(i)
        rets, ref, _vols, betas = window(session_of(i))
        if book is not None:
            held = book
            exposure = sum(w * betas[s] for s, w in book.items())  # type: ignore[operator]
            bridged = i in bridge
            hedge = -exposure if bridged else 0.0
        if held is None:
            rows.append({"i": i, "book": None, "held": None, "scale": None, "set": False})
            continue
        if book is not None:
            sigma = book_sigma(held, hedge, rets, ref) if sized else None
            size = scale(sigma, size, sigma_missing=sigma_missing) if sized else 1.0
        rows.append({"i": i, "book": book, "held": held, "exposure": exposure, "bridged": bridged,
                     "hedge": hedge, "sigma": sigma, "scale": size, "set": book is not None})
    return rows


def door(*, points: Sequence[tuple[str, str]], gaps: Sequence[Mapping[str, float]], sessions: Sequence[str],
         closes: Mapping[str, Mapping[str, float]], reference: Mapping[str, float], bridge: set[int],
         trades: Sequence[Mapping[str, int]], premium: Sequence[Mapping[str, float]],
         groups: Mapping[str, Mapping[str, float]], cash_names: set[str], middle_name: str, clock: str,
         weekday: int | None, sigma_missing: str, seed: str, band_floor_sessions: int) -> dict[str, Any]:
    """Every door line and fact cell in one pass, pooled (§350.2, §357.4). ``points``/``gaps`` as for
    :func:`persistence`; ``closes`` are the cash side's adjusted daily closes by name and session and
    ``reference`` the S&P 500 ETF's (§340.4); ``bridge`` the points with an SP500 perp bar (§340.1);
    ``trades[i]`` the perp bar's trade count of every name with a bar at point i, zeros included;
    ``premium[i]`` the venue's premium paired with point i (the pairing is the registration's); ``groups`` the
    four same-underlying groups of §341.3 (MU/MUU, SNDK/SNXX, EWY/KORU, SOXL/SOXS), each name with its factor
    on the underlying: -1 for the inverse fund, and whether a leveraged fund counts by its multiple is the
    registration's; ``cash_names`` the names Toss returned bars for (§334.2). The rest are the registration's
    choices; ``band_floor_sessions`` is the turnover band's floor in sessions (§357.4 puts the band under the
    60-day floor): sessions where a book was set for a daily book, sessions one was held for a weekly book
    (Thomas 2026-12-15, §381).
    ``stops`` lists every stop that fired, in the order the record numbers them. Only a dict is returned: what
    reaches standard output, and how its counts are masked, is the door PR's."""
    order = {session: k for k, session in enumerate(sessions)}
    window = panel_window(sessions, closes, reference)

    def book_at(i: int, scores: Mapping[str, float] | None = None) -> dict[str, float] | None:
        _rets, _ref, vols, betas = window(order[points[i][0]])
        return side_weights(gaps[i] if scores is None else scores, vols, betas, middle_name=middle_name)

    out: dict[str, Any] = {}
    stops: list[str] = []
    lags = {f"p{lag}": persistence(points, gaps, sessions, lag) for lag in PERSISTENCE_LAGS}
    out["persistence"] = lags
    period = period_rule(*(lags[f"p{lag}"]["value"] for lag in PERSISTENCE_LAGS))
    out["period"] = period
    out["no_toss_bars"] = mask(len(set(SYMBOLS) - set(cash_names)))
    out["intraday"] = {f"{lag}h": intraday_persistence(points, gaps, lag)["value"] for lag in range(1, 7)}
    gap = gap_line(points, gaps, book_at)
    spans = {**{f"p{lag}": lags[f"p{lag}"]["sessions"] for lag in PERSISTENCE_LAGS}, "gap_line": gap["sessions"]}
    if min(spans.values()) < DOOR_MIN_SESSIONS:  # the fifth stop: no line is read, so none is shown
        return {"stops": ["STOP_DOOR_DAYS"], "sessions": spans}
    if period.startswith("STOP"):
        stops.append(period)
    out["gap_line"] = gap
    if gap["stop"]:
        stops.append("STOP_GAP_LINE")

    pairs = [rank_corr([(gaps[i][s], premium[i][s]) for s in sorted(set(gaps[i]) & set(premium[i]))])
             for i in range(len(points)) if len(set(gaps[i]) & set(premium[i])) >= CELL_MIN_NAMES]
    corr = [p for p in pairs if p is not None]
    corr_sessions = {points[i][0] for i in range(len(points)) if len(set(gaps[i]) & set(premium[i])) >= CELL_MIN_NAMES}
    out["premium"] = floored(sum(corr) / len(corr) if corr else None, CELL_MIN_NAMES if corr else 0, len(corr_sessions))
    signal = [trades[i][s] for i in range(len(points)) for s in gaps[i] if s in trades[i]]
    bars = [n for row in trades for n in row.values()]
    cuts = statistics.quantiles(signal, n=20, method="inclusive") if len(signal) >= 2 else None
    seen = len({s for i in range(len(points)) for s in gaps[i]}), len({p[0] for p in points})
    out["stale"] = {"trades_p5_25_50_75": floored([cuts[0], cuts[4], cuts[9], cuts[14]] if cuts else None, *seen),
                    "zero_trade_share": floored(sum(1 for n in bars if n == 0) / len(bars) if bars else None,
                                                *seen)}

    if period in ("DAILY", "WEEKLY"):
        picks = decision_points(points, period, clock=clock, weekday=weekday)
        rows = book_settings(picks, book_at, window, lambda i: order[points[i][0]], bridge, sigma_missing=sigma_missing)
        books = [r["book"] for r in rows]
        scales = [r["scale"] if r["set"] else None for r in rows]   # the scale is set only where a book is
        live = [r for r in rows if r["set"]]
        sigma_none = sum(1 for r in live if r["sigma"] is None)
        cost = 0.0
        for before, now in zip(live, live[1:]):  # a changed scale trades the whole book by the change
            cost += abs(now["scale"] - before["scale"]) * (sum(abs(w) for w in now["held"].values())
                                                           + abs(now["hedge"])) * UNIT_COST / 2
        hedges = [(r["bridged"], r["exposure"], points[r["i"]][0]) for r in live]
        sized = [(points[i][0], s) for i, s in zip(picks, scales) if s is not None]
        months: dict[str, list[float]] = {}
        for session, s in sized:
            months.setdefault(session[:7], []).append(s)
        month_sessions = Counter(session[:7] for session in {session for session, _ in sized})
        out["size"] = {"by_month_quartiles": {m: floored(quartiles(v), CELL_MIN_NAMES, month_sessions[m])
                                              for m, v in sorted(months.items())},
                       "share_below_one": sum(1 for _, s in sized if s < 1) / len(sized) if sized else None,
                       "sigma_missing": sigma_none, "paper_cost_of_scale_changes": cost}
        def leftover(rows: list[tuple[bool, float, str]]) -> dict[str, Any]:
            values = [e for _, e, _ in rows]
            span = len({session for _, _, session in rows})
            return {"mean": floored(statistics.fmean(values), CELL_MIN_NAMES, span) if values else None,
                    "mean_abs": floored(statistics.fmean(abs(e) for e in values), CELL_MIN_NAMES, span)
                    if values else None,
                    "max_abs": floored(max(abs(e) for e in values), CELL_MIN_NAMES, span) if values else None,
                    "settings": len(rows)}

        # The book's leftover beta before the bridge, Σ weight × beta: where the bridge is held it is the
        # bridge's size (§357.4 cell 5), where it is not it is what stays unhedged (§339.4, §340.1).
        out["bridge"] = {"with": leftover([r for r in hedges if r[0]]), "without": leftover([r for r in hedges if not r[0]])}
        nets, side_corr, side_counts = [], [], []
        for i, book in zip(picks, books):
            if book is None:
                continue
            nets += [abs(sum(f * book.get(s, 0.0) for s, f in names.items())) for names in groups.values()]
            rets = window(order[points[i][0]])[0]
            for sign in (-1, 1):
                side = sorted(s for s, w in book.items() if (w > 0) == (sign > 0))
                side_counts.append(len(side))
                for a_, b_ in ((a_, b_) for n, a_ in enumerate(side) for b_ in side[n + 1:]):
                    days = sorted(set(rets[a_]) & set(rets[b_]))
                    if len(days) >= VOL_MIN_RETURNS:
                        try:
                            side_corr.append(statistics.correlation([rets[a_][d] for d in days],
                                                                    [rets[b_][d] for d in days]))
                        except statistics.StatisticsError:
                            pass
        span = len({points[i][0] for i, book in zip(picks, books) if book is not None})
        out["same_bet"] = {"group_net_mean_abs": floored(statistics.fmean(nets), CELL_MIN_NAMES, span) if nets else None,
                           "side_corr_mean": floored(statistics.fmean(side_corr), CELL_MIN_NAMES, span)
                           if side_corr else None,
                           "side_names_quartiles": floored(quartiles(side_counts), CELL_MIN_NAMES, span)}
        in_force = [(order[points[i][0]], book) for i, book in zip(picks, books) if book is not None]
        shares, hit_names, hit_days = [], set(), 0
        for k in range(len(sessions)):
            held_now = None
            for when, book in in_force:
                if when < k:
                    held_now = book
            if held_now is None:
                continue
            rets, _ref, vols, _betas = window(k)
            jumps = set()
            for s in held_now:
                before, now = closes.get(s, {}).get(sessions[k - 1]), closes.get(s, {}).get(sessions[k])
                if before and now is not None and vols.get(s) and abs(now / before - 1) > JUMP_MULTIPLE * vols[s]:
                    jumps.add(s)
            gross = sum(abs(w) for w in held_now.values())
            shares.append(sum(abs(held_now[s]) for s in jumps) / gross)
            hit_names |= jumps
            hit_days += bool(jumps)
        out["jumps"] = {"days": hit_days,
                        "share": floored(statistics.fmean(shares) if shares else None, len(hit_names), hit_days)}
        rho = lags["p1" if period == "DAILY" else "p5"]["value"]
        names = sorted({s for i in picks for s in gaps[i]})
        mine = turnover(books)
        controls = []
        for b in range(TURNOVER_CONTROLS):
            streams = control_scores(names, rho, len(picks), seed=seed, book=b)
            controls.append(turnover([book_at(i, {s: streams[n][s] for s in gaps[i]}) for n, i in enumerate(picks)]))
        valid = [c for c in controls if c is not None]
        base = statistics.fmean(valid) if valid else 0.0
        ratio = mine / base if mine is not None and base > 0 else None
        set_on = len({points[i][0] for i, book in zip(picks, books) if book is not None})
        first = next((r["i"] for r in rows if r["set"]), None)
        # Thomas 2026-12-15 "예, 든 세션으로" (§381), asked of the weekly book only: its floor counts the sessions
        # a book was held, from the first session one was set to the window's end (§339.1 keeps what is held).
        # A daily book's floor still counts the sessions where one was set.
        held_on = len({points[k][0] for k in range(first, len(points))}) if first is not None else 0
        if (held_on if period == "WEEKLY" else set_on) < band_floor_sessions:
            out["turnover"] = {"ratio": "UNCOUNTABLE", "settings": set_on, "held_sessions": held_on}
            stops.append("STOP_DOOR_DAYS")
        else:
            out["turnover"] = {"ratio": ratio, "settings": set_on, "held_sessions": held_on}
            if ratio is None or not TURNOVER_BAND[0] <= ratio <= TURNOVER_BAND[1]:
                stops.append("STOP_TURNOVER_BAND")
    out["stops"] = stops
    return out


# -- the return reading: a draft, wired to no run ------------------------------------------------------
# Thomas 2026-12-14 "예, 수익 읽기 짜기" (loop record §380, PR #1474). It reads only behind a door that stopped
# nothing (§350.2, §355.1). The judgment's four lines (§355.1), the day and the months (§353.1), the
# denominator 2 (§352.1), 9.46 bp and the hourly funding (§354.1), the fill at the next point (§358.1) and the
# fact cells 5, 7, 8 and 11 (§357.4) are the record's; every choice the record left to the registration is an
# argument without a default. Pooled numbers only: no name, no per-name row. Not built here: cell 10 (the
# book priced on Toss's cash closes), which waits on the depth of Toss's bars.

CONTROL_BOOKS = 300
P_LINE = 0.05
SHARPE_LINE, PERCENT_LINE, DRAWDOWN_LINE = 1.0, 15.0, -0.30
LISTING_AGE_DAYS = 90
FUNDING_SIDES = ("long_pays_positive", "short_pays_positive")
# How a listed split or reverse split meets a held position (loop §386.3). The venue settles every open position
# at the cash closing auction and reopens the market at the split-adjusted price; existing positions are not
# rescaled or reopened (the corporate-action notices of 2026-11-19 and 2026-12-07). Which way the reading follows is the
# registration's, so there is no default: "count_next_fill" closes the position at the settle price and
# buys back at the next fill point whose target holds the name (§386.3 가1); "count_first_bar" buys back the
# last target at the first bar with a trade after the settlement (가2); "splice" holds through and joins the
# prices by the ratio (나). Keeping the name out before the event (다) needs a date the event was knowable
# on, which is not read, so it is not offered.
SETTLEMENTS = ("count_next_fill", "count_first_bar", "splice")
# The guard against a split nobody listed (loop §386.4): a perp's day-over-day ratio set against the cash side's
# adjusted return for the same two sessions. A split or reverse split moves the perp alone; a real move shows
# on both. 0.3 in log terms is a choice made here (§386.4 [내 고름]): it catches a 3-for-2 split (0.405) and
# stays far from a day's own noise between a perp's last in-session bar and the cash close.
PRICE_STEP_BOUND = 0.3


def utc_day(hour_end: datetime.datetime) -> datetime.date:
    """The UTC day an hour bar belongs to: the bar ending at 00:00 is the day before's last (§352.4)."""
    return (hour_end - datetime.timedelta(seconds=1)).date()


def held_book(rows: Sequence[Mapping[str, Any]], *, offset: int, point_hours: Sequence[datetime.datetime],
              hours: Sequence[datetime.datetime], prices: Mapping[str, Mapping[datetime.datetime, float]],
              trades_at: Mapping[str, Mapping[datetime.datetime, int]],
              funding: Mapping[str, Mapping[datetime.datetime, float]], funding_sign: str, bridge_name: str,
              unit: float, listed: Mapping[str, datetime.date], session_days: set[str],
              events: Sequence[Mapping[str, Any]], settlement: str) -> dict[str, Any]:
    """The book's hourly accounts, by UTC day. Each setting's target (scale × weight, and scale × the bridge on
    ``bridge_name``) is bought at the close of the point ``offset`` points after it (1: the next point, §358.1;
    2: the one-point-later book, §357.4). A quantity is held to the next fill, so a position's value moves
    with its own price; the trade at a fill is the difference between the target and what the position has
    become, at ``unit`` a unit traded (§354.1). Funding is paid each hour on what the position is worth then,
    at that hour's rate; ``funding_sign`` says which side pays a positive rate. A name enters or leaves only
    on a bar with a trade (§357.3); otherwise its position stays as it is and the miss is counted. An hour
    without a price bar carries the last price. Net is also split by listing age over every hour handed in
    (§357.4 cell 11, §334.3), the bridge in neither part; a name without a listing date stops the reading, and
    each part counts its names and the sessions (``session_days``) it was held on. A fill whose hour is not
    among ``hours`` stops the reading rather than vanish.

    ``events`` are the listed splits and reverse splits, each ``{"name", "hour", "ratio", "price"}``: the UTC
    hour end the venue settles in, the new shares per old share (8 for an 8-for-1 split, 0.125 for a 1-for-8
    reverse split) and the settle price, or ``None`` to stand in the perp's last price at that hour (the
    documented price is the cash close; the stand-in misses the gap at the close, §386.3). ``settlement`` is
    one of ``SETTLEMENTS``. Settling costs nothing (the notices); buying back is an ordinary trade at ``unit``.
    Under "count_first_bar" the buy-back is outside any fill, so it is counted apart (``reentered``) and not in
    the turnover per fill. An event whose hour is not among ``hours`` stops the reading."""
    if funding_sign not in FUNDING_SIDES:
        raise ValueError(f"funding_sign must be one of {FUNDING_SIDES}")
    if settlement not in SETTLEMENTS:
        raise ValueError(f"settlement must be one of {SETTLEMENTS}")
    at_hour: dict[datetime.datetime, list[Mapping[str, Any]]] = {}
    for event in events:
        if event["hour"] not in hours:
            raise ValueError("EVENT_HOUR_MISSING: a listed event's hour is not among the hours handed in")
        if not event["ratio"] > 0:
            raise ValueError("EVENT_RATIO_NOT_POSITIVE")
        at_hour.setdefault(event["hour"], []).append(event)
    sign = 1.0 if funding_sign == FUNDING_SIDES[0] else -1.0
    fills: dict[datetime.datetime, dict[str, float]] = {}
    for row in rows:
        if not row["set"]:  # no new book: what is held stays as it is (§339.1)
            continue
        target = {s: row["scale"] * w for s, w in row["held"].items()}
        if row["hedge"]:
            target[bridge_name] = row["scale"] * row["hedge"]
        fills[point_hours[row["i"] + offset]] = target
    if missing := set(fills) - set(hours):
        raise ValueError(f"FILL_HOUR_MISSING: {len(missing)} fill hours are not among the hours handed in")
    held: dict[str, float] = {}
    last: dict[str, float] = {}
    daily: dict[datetime.date, dict[str, float]] = {}
    ages = {"young": 0.0, "old": 0.0}
    age_names: dict[str, set[str]] = {"young": set(), "old": set()}
    age_days: dict[str, set[str]] = {"young": set(), "old": set()}
    traded: list[float] = []
    counts = Counter({"unfilled": 0, "carried_hours": 0, "funding_missing_hours": 0, "settled": 0,
                      "settled_at_perp_price": 0, "reentered": 0})
    aimed: dict[str, float] = {}       # each name's target at the last fill, for "count_first_bar"
    waiting: set[str] = set()          # names settled and not yet bought back under "count_first_bar"

    def age(s: str, day: datetime.date) -> str | None:
        if s == bridge_name:
            return None
        if s not in listed:
            raise ValueError("LISTING_DATE_MISSING: a held name has no listing date (§334.3)")
        bucket = "young" if (day - listed[s]).days < LISTING_AGE_DAYS else "old"
        age_names[bucket].add(s)
        if day.isoformat() in session_days:
            age_days[bucket].add(day.isoformat())
        return bucket

    def splice(hour: datetime.datetime) -> None:
        """Under "splice", what is held when the hour ends, a buy at this hour included, is read on the old
        share basis from here on: the next price is divided back by the ratio."""
        if settlement != "splice":
            return
        for event in at_hour.get(hour, ()):
            if event["name"] in held:
                last[event["name"]] /= event["ratio"]
                counts["settled"] += 1

    for hour in hours:
        day = utc_day(hour)
        book = daily.setdefault(day, {"gross": 0.0, "funding": 0.0, "cost": 0.0})
        for s, value in list(held.items()):
            price = prices.get(s, {}).get(hour)
            if price is None:
                counts["carried_hours"] += 1
                now = value
            else:
                now = value * price / last[s]
                last[s] = price
            rate = funding.get(s, {}).get(hour)
            if rate is None:
                counts["funding_missing_hours"] += 1
                pay = 0.0
            else:
                pay = -sign * now * rate
            book["gross"] += now - value
            book["funding"] += pay
            held[s] = now
            if (bucket := age(s, day)) is not None:
                ages[bucket] += now - value + pay
        settled_now: set[str] = set()     # halted for the rest of this hour: nothing is bought at the old basis
        for event in at_hour.get(hour, ()) if settlement != "splice" else ():
            s = event["name"]
            settled_now.add(s)                  # held or not, nothing is bought in the settle hour
            if s not in held:
                continue
            if event["price"] is None:
                counts["settled_at_perp_price"] += 1
            else:                               # mark to the settle price before the position closes
                now = held[s] * event["price"] / last[s]
                book["gross"] += now - held[s]
                if (bucket := age(s, day)) is not None:
                    ages[bucket] += now - held[s]
                held[s] = now
            held.pop(s)
            last.pop(s)
            counts["settled"] += 1
            if settlement == "count_first_bar" and aimed.get(s):
                waiting.add(s)
        target = fills.get(hour)
        if target is None:
            for s in sorted(waiting - settled_now):
                price = prices.get(s, {}).get(hour)
                if price is None or trades_at.get(s, {}).get(hour, 0) < 1:
                    continue
                want = aimed.get(s, 0.0)
                waiting.discard(s)
                if not want:
                    continue
                book["cost"] += abs(want) * unit
                if (bucket := age(s, day)) is not None:
                    ages[bucket] -= abs(want) * unit
                held[s], last[s] = want, price
                counts["reentered"] += 1
            splice(hour)
            continue
        waiting &= settled_now                   # a fill sets every name afresh, but not one halted this hour
        aimed = dict(target)
        moved = 0.0
        for s in sorted(set(held) | set(target)):
            want, have = target.get(s, 0.0), held.get(s, 0.0)
            if want == have:
                continue
            price = prices.get(s, {}).get(hour)
            if price is None or trades_at.get(s, {}).get(hour, 0) < 1 or s in settled_now:
                counts["unfilled"] += 1
                continue
            paid = abs(want - have) * unit
            moved += abs(want - have)
            book["cost"] += paid
            if (bucket := age(s, day)) is not None:
                ages[bucket] -= paid
            if want:
                held[s], last[s] = want, price
            else:
                held.pop(s)
                last.pop(s)
        traded.append(moved / 2)
        splice(hour)
    for book in daily.values():
        book["net"] = book["gross"] + book["funding"] - book["cost"]
    first = min((utc_day(h) for h in fills), default=None)
    return {"daily": daily, "first_day": first, "ages": {k: floored(v / 2 * 100, len(age_names[k]), len(age_days[k]))
                                                          for k, v in ages.items()},
            "ages_raw": ages, "turnover": statistics.fmean(traded) if traded else None, "counts": dict(counts),
            "bridge_from": min((utc_day(point_hours[r["i"] + offset]) for r in rows
                                if r["set"] and r["bridged"]), default=None)}


def price_steps(*, prices: Mapping[str, Mapping[datetime.datetime, float]],
                closes: Mapping[str, Mapping[str, float]], sessions: Sequence[str],
                events: Sequence[Mapping[str, Any]], bound: float = PRICE_STEP_BOUND) -> dict[str, int]:
    """Check every name handed in for a price step the cash side does not share, before any book runs (loop
    §386.4). For each name, its perp price at the last hour end inside each regular session that has one is
    paired with the cash side's adjusted close of that session; two such sessions in a row give a perp log
    return and a cash log return. A listed event at or after the first hour and before the second (its hour is
    the settle hour, whose price is still on the old basis) adds log(ratio) to the perp's side.
    A difference past ``bound`` with no listed event stops the reading (``UNLISTED_PRICE_STEP``); one past it
    with a listed event means the event does not match the prices (``LISTED_EVENT_STEP_MISMATCH``). A name
    with no cash closes, or with closes that make no pair, cannot be checked and is counted.

    Each listed event is also checked on the perp alone, because ``held_book`` settles after it marks the
    event's hour: the last perp price at or before the hour and the first after it must differ by the ratio,
    within ``bound`` (``EVENT_HOUR_MISMATCH`` otherwise; ``EVENT_PRICES_MISSING`` when either is absent). An
    event listed an hour early or late fails here and nowhere else.

    What it cannot see (loop §387): a split in cash closes that come back unadjusted moves both sides, so an
    unlisted one passes and a listed one shows as a mismatch; hours before the first paired session's final
    in-session bar and after the last one's are not paired. Only counts come back, never a name."""
    out = Counter({"pairs": 0, "names_unchecked": 0, "events_met": 0, "events_checked": 0})
    unlisted = mismatched = 0
    by_name: dict[str, list[Mapping[str, Any]]] = {}
    for event in events:
        if not event["ratio"] > 0:
            raise ValueError("EVENT_RATIO_NOT_POSITIVE")
        by_name.setdefault(event["name"], []).append(event)
        series = prices.get(event["name"], {})
        before = [h for h in series if h <= event["hour"]]
        after = [h for h in series if h > event["hour"]]
        if not before or not after:
            raise ValueError("EVENT_PRICES_MISSING: a listed event has no perp price on one side of its hour")
        step = math.log(series[min(after)] / series[max(before)]) + math.log(event["ratio"])
        if abs(step) > bound:
            raise ValueError("EVENT_HOUR_MISMATCH: a listed event's ratio is not the perp's step at its hour")
        out["events_checked"] += 1
    ends = {session: hour_ends(session) for session in sessions}
    for name in sorted(prices):
        cash = closes.get(name)
        if not cash:
            out["names_unchecked"] += 1
            continue
        before: tuple[datetime.datetime, float, float] | None = None
        pairs = out["pairs"]
        for session in sessions:
            perp = next(((h, prices[name][h]) for h in reversed(ends[session]) if h in prices[name]), None)
            if perp is None or session not in cash:
                continue
            if before is not None:
                (h0, p0, c0), (h1, p1), c1 = before, perp, cash[session]
                diff = math.log(p1 / p0) - math.log(c1 / c0)
                spanned = [e for e in by_name.get(name, ()) if h0 <= e["hour"] < h1]
                for event in spanned:
                    diff += math.log(event["ratio"])
                    out["events_met"] += 1
                out["pairs"] += 1
                if abs(diff) > bound:
                    if spanned:
                        mismatched += 1
                    else:
                        unlisted += 1
            before = (perp[0], perp[1], cash[session])
        if out["pairs"] == pairs:
            out["names_unchecked"] += 1
    if unlisted:
        raise ValueError(f"UNLISTED_PRICE_STEP: {unlisted} perp step(s) the cash side does not share and no "
                         "listed event explains")
    if mismatched:
        raise ValueError(f"LISTED_EVENT_STEP_MISMATCH: {mismatched} listed event(s) do not match the prices")
    return dict(out)


def day_series(daily: Mapping[datetime.date, Mapping[str, float]], first: datetime.date, end: datetime.date,
               key: str = "net") -> dict[datetime.date, float]:
    """Every UTC day from the book's first day to ``end``, as that day's amount ÷ 2 (§352.1, §352.4); a day the
    book did not stand is 0."""
    out, day = {}, first
    while day <= end:
        out[day] = daily.get(day, {}).get(key, 0.0) / 2
        day += datetime.timedelta(days=1)
    return out


def full_months(first: datetime.date, end: datetime.date) -> list[str]:
    """The complete calendar months from the first one starting on or after ``first`` to the last one ending
    on or before ``end`` (§353.1)."""
    months, year, month = [], first.year, first.month
    if first.day != 1:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    while True:
        start = datetime.date(year, month, 1)
        after = datetime.date(year + 1, 1, 1) if month == 12 else datetime.date(year, month + 1, 1)
        if after - datetime.timedelta(days=1) > end:
            return months
        months.append(start.strftime("%Y-%m"))
        year, month = after.year, after.month


def year_numbers(series: Mapping[datetime.date, float], months: Sequence[str]) -> dict[str, Any]:
    """The record's arithmetic on complete months (`basket_search.annual_sharpe`, `total_position_annual_pct`):
    the annual Sharpe of the monthly sums × √12 and the yearly percent on the total of 2."""
    sums = dict.fromkeys(months, 0.0)
    for day, value in series.items():
        if (key := day.strftime("%Y-%m")) in sums:
            sums[key] += value
    values = [sums[m] for m in months]
    sharpe = None
    if len(values) >= 2 and statistics.stdev(values) != 0:
        sharpe = round(statistics.fmean(values) / statistics.stdev(values) * math.sqrt(12), 3)
    percent = round(sum(values) * 100 / (len(values) / 12), 2) if values else None
    return {"sharpe": sharpe, "percent": percent, "months": len(values), "monthly": values}


def drawdown(series: Mapping[datetime.date, float]) -> float:
    """The record's drawdown (`funding_basis.max_drawdown`): the summed level's deepest fall from its peak,
    the start's 0 included; not compounded."""
    peak = level = worst = 0.0
    for day in sorted(series):
        level += series[day]
        peak = max(peak, level)
        worst = min(worst, level - peak)
    return worst


def judged(daily: Mapping[datetime.date, Mapping[str, float]], first: datetime.date,
           end: datetime.date) -> dict[str, Any]:
    """Sharpe and percent on the complete months; the drawdown from the book's first day (§352.4)."""
    series = day_series(daily, first, end)
    numbers = year_numbers(series, full_months(first, end))
    return {"sharpe": numbers["sharpe"], "percent": numbers["percent"], "months": numbers["months"],
            "drawdown": drawdown(series)}


def control_p(sharpe: float | None, controls: Sequence[float | None]) -> float | None:
    """(1 + the controls at or above the book) ÷ (controls + 1) (§354.4). A control without a Sharpe counts as
    at or above: the side that cannot lower p."""
    if sharpe is None:
        return None
    return (1 + sum(1 for c in controls if c is None or c >= sharpe)) / (len(controls) + 1)


def bridge_months(months: Sequence[str], split_at: datetime.date | None) -> tuple[list[str], list[str]]:
    """Complete months wholly before the first bridged fill, and those starting on or after it; the month it
    falls in is in neither (§340.1: the two parts are written apart). No bridge: every month is before."""
    if split_at is None:
        return list(months), []
    start = lambda m: datetime.date.fromisoformat(m + "-01")  # noqa: E731
    before = [m for m in months if full_months(start(m), split_at - datetime.timedelta(days=1))[:1] == [m]]
    return before, [m for m in months if start(m) >= split_at]


def clears(numbers: Mapping[str, Any], p: float | None) -> bool:
    """The four lines (§355.1): Sharpe at least 1.0, at least 15% a year, a drawdown shallower than −30%
    (equal fails), p below 0.05."""
    return (numbers["sharpe"] is not None and numbers["sharpe"] >= SHARPE_LINE
            and numbers["percent"] is not None and numbers["percent"] >= PERCENT_LINE
            and numbers["drawdown"] > DRAWDOWN_LINE and p is not None and p < P_LINE)


def read_returns(*, door_out: Mapping[str, Any], points: Sequence[tuple[str, str]],
                 point_hours: Sequence[datetime.datetime], gaps: Sequence[Mapping[str, float]],
                 sessions: Sequence[str], closes: Mapping[str, Mapping[str, float]],
                 reference: Mapping[str, float], bridge: set[int], hours: Sequence[datetime.datetime],
                 prices: Mapping[str, Mapping[datetime.datetime, float]],
                 trades_at: Mapping[str, Mapping[datetime.datetime, int]],
                 funding: Mapping[str, Mapping[datetime.datetime, float]], funding_sign: str, bridge_name: str,
                 listed: Mapping[str, datetime.date], middle_name: str, clock: str, weekday: int | None,
                 sigma_missing: str, seed: str, span_end: datetime.date,
                 events: Sequence[Mapping[str, Any]], settlement: str,
                 controls: int = CONTROL_BOOKS) -> dict[str, Any]:
    """The first judgment and its facts, read once (§353.1), behind a door that stopped nothing. The door's
    inputs are handed in again with the perp's hourly closes, trade counts and funding, ``point_hours[i]``
    the UTC hour end of point i, and ``span_end`` the registered last day (the last complete month before the
    registration reaches main). Data past ``span_end`` is refused, not cut. ``controls`` is 300 in the record;
    a smaller count is for invented panels. ``events`` and ``settlement`` are as for :func:`held_book`; every
    name handed in passes :func:`price_steps` before any book runs."""
    if door_out.get("stops") or door_out.get("period") not in ("DAILY", "WEEKLY"):
        return {"refused": list(door_out.get("stops") or [door_out.get("period")])}
    end = datetime.datetime.combine(span_end + datetime.timedelta(days=1), datetime.time(0),
                                    tzinfo=datetime.timezone.utc)
    if any(h > end for h in hours) or any(h > end for h in point_hours):
        raise ValueError("READ_PAST_SPAN_END: the handed data runs past the registered last day")
    steps = price_steps(prices=prices, closes={**closes, bridge_name: reference}, sessions=sessions,
                        events=events)                      # the bridge is checked against the reference
    period = door_out["period"]
    order = {session: k for k, session in enumerate(sessions)}
    window = panel_window(sessions, closes, reference)
    picks = decision_points(points, period, clock=clock, weekday=weekday)

    def book_at(i: int, scores: Mapping[str, float] | None = None) -> dict[str, float] | None:
        _rets, _ref, vols, betas = window(order[points[i][0]])
        return side_weights(gaps[i] if scores is None else scores, vols, betas, middle_name=middle_name)

    def settings(at: Callable[[int], dict[str, float] | None], sized: bool = True) -> list[dict[str, Any]]:
        return book_settings(picks, at, window, lambda i: order[points[i][0]], bridge,
                             sigma_missing=sigma_missing, sized=sized)

    def run(rows: Sequence[Mapping[str, Any]], offset: int = 1, unit: float = UNIT_COST) -> dict[str, Any]:
        return held_book(rows, offset=offset, point_hours=point_hours, hours=hours, prices=prices,
                         trades_at=trades_at, funding=funding, funding_sign=funding_sign,
                         bridge_name=bridge_name, unit=unit, listed=listed, session_days=set(sessions),
                         events=events, settlement=settlement)

    rows = settings(book_at)
    book = run(rows)
    first = book["first_day"]
    if first is None:
        return {"refused": ["NO_BOOK"]}
    numbers = judged(book["daily"], first, span_end)

    rho = door_out["persistence"]["p1" if period == "DAILY" else "p5"]["value"]
    names = sorted({s for i in picks for s in gaps[i]})
    step = {i: n for n, i in enumerate(picks)}
    control_sharpes = []
    for b in range(controls):
        streams = control_scores(names, rho, len(picks), seed=seed, book=b)
        at = (lambda streams: lambda i: book_at(i, {s: streams[step[i]][s] for s in gaps[i]}))(streams)
        control_sharpes.append(judged(run(settings(at))["daily"], first, span_end)["sharpe"])
    p = control_p(numbers["sharpe"], control_sharpes)
    found = [c for c in control_sharpes if c is not None]

    months = full_months(first, span_end)
    series = {k: day_series(book["daily"], first, span_end, k) for k in ("gross", "funding", "cost", "net")}
    in_months = lambda s: sum(v for d, v in s.items() if d.strftime("%Y-%m") in months)  # noqa: E731
    before, after = bridge_months(months, book["bridge_from"])
    live = [r for r in rows if r["set"]]

    def leftover(part: list[Mapping[str, Any]]) -> dict[str, Any]:
        values = [r["exposure"] * r["scale"] for r in part]
        span = len({points[r["i"]][0] for r in part})
        if not values:
            return {"mean": None, "mean_abs": None, "max_abs": None, "settings": 0}
        return {"mean": floored(statistics.fmean(values), CELL_MIN_NAMES, span),
                "mean_abs": floored(statistics.fmean(abs(v) for v in values), CELL_MIN_NAMES, span),
                "max_abs": floored(max(abs(v) for v in values), CELL_MIN_NAMES, span), "settings": len(part)}
    return {
        "judgment": {**numbers, "p": p, "clears": clears(numbers, p)},
        "controls": {"books": controls, "with_sharpe": len(found),
                     "mean": statistics.fmean(found) if found else None,
                     "p95": statistics.quantiles(found, n=20, method="inclusive")[18] if len(found) >= 2 else None,
                     "max": max(found, default=None)},
        "delayed": judged(run(rows, offset=2)["daily"], first, span_end),
        "cost_double": judged(run(rows, unit=2 * UNIT_COST)["daily"], first, span_end),
        "unsized": judged(run(settings(book_at, sized=False))["daily"], first, span_end),
        "parts_percent": {k: in_months(series[k]) * 100 for k in ("gross", "funding", "cost", "net")},
        "monthly_percent": dict(zip(months, (v * 100 for v in year_numbers(series["net"], months)["monthly"]))),
        "bridge_before": year_numbers(series["net"], before) | {"monthly": None},
        "bridge_after": year_numbers(series["net"], after) | {"monthly": None},
        "listing_age_percent": book["ages"],
        "bridge_size": {"with": leftover([r for r in live if r["bridged"]]),
                        "without": leftover([r for r in live if not r["bridged"]])},
        "turnover_per_fill": book["turnover"],
        "counts": book["counts"],
        "price_steps": steps,
        "span": {"first_day": first.isoformat(), "end": span_end.isoformat(), "months": len(months)},
    }


# -- the entry ----------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None, *, now: Callable[[], str] = timeutil.utc_now_iso,
         schedule: Callable[[], tuple[list[Any], list[dict[str, Any]]]] = read_schedule,
         clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> int:
    parser = argparse.ArgumentParser(prog="equity_perp_toss", description=__doc__.splitlines()[0])
    parser.add_argument("run", choices=("count",), help="the registered run")
    parser.add_argument("--run", dest="call_toss", action="store_true",
                        help="call Toss; without it this is a preflight that asks Toss for nothing")
    args = parser.parse_args(argv)

    out = [f"run: {args.run}", f"mode: {'run' if args.call_toss else 'preflight'}",
           f"names: {len(SYMBOLS)}", f"end_date: {END_DATE}"]
    terminal: list[str] = []
    try:
        feed = toss_account.select_holdings_feed()
    except (ToolError, ToolBlocked, SafetyGateBlocked):
        feed = None
    blocked, fire_in = refusals(now(), feed=feed, schedule=schedule)
    out.append(f"holdings_fire_in_seconds: {'unknown' if fire_in is None else fire_in}")
    if blocked:
        out.append(f"refused: {','.join(blocked)}")
        code = EXIT_REFUSED
    elif not args.call_toss:
        out.append(f"preflight: OK (would send {len(SYMBOLS) + 1} requests, "
                   f"{2 * len(SYMBOLS) + 1} if the batch is refused)")
        code = EXIT_OK
    else:
        refuse_reissue(feed)
        try:
            summary, terminal = count(feed, clock=clock, sleep=sleep)
            out += summary
            code = EXIT_OK
        except Stopped as stop:
            # The stop's name and no cell: how far the run got is a fact about one name.
            out.append(f"stopped: {stop.name}")
            terminal = [f"stopped: {stop.name} - {stop.detail}"]
            code = EXIT_STOPPED
        except Exception as crash:  # noqa: BLE001 - a failure with no name of its own still stops with one
            out.append("stopped: UNEXPECTED")
            terminal = [f"stopped: UNEXPECTED - {type(crash).__name__}"]
            code = EXIT_STOPPED
    # Printed once, at the end: a crash leaves the summary empty, never half of one.
    if terminal:
        print("\n".join(terminal), file=sys.stderr)
    print("\n".join(out))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
