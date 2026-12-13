#!/usr/bin/env python3
"""The equity-perp gap book's Toss-side research runs — one entry, Thomas's terminal only.

CLAUDE.md names this script as the one way Toss information reaches Claude besides the holdings
surfaces: a registered research summary. Every run is registered in ``docs/history/`` before it is
run. This file carries the first run, the **bar count**
(``docs/history/2026-12-13-equity-perp-toss-research.md``); the pull, the door and the return read
are added here by later PRs, each with its own registration.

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
import math
import sys
import time
from collections import Counter
from typing import Any, Callable, Sequence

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
