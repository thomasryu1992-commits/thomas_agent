"""The equity-perp research's Toss-side entry script, run 1: the bar count.

No test here opens a socket: ``urlopen`` is replaced in the feed's module, and the fake fails hard on
any path but the token, stock-info and candle ones. What is pinned is what the run DOES against that
transport: it refuses before any token, it issues one token and never a second, only 404
``stock-not-found`` is "absent", every other failure stops with nothing retried, and what reaches
standard output never tells one name's fact. Every price in the fake is a sentinel string, so a test
can show that no price reaches either stream.
"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import math
import os
import subprocess
import statistics
import sys
import tarfile
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

from runtime.mvp_runtime import scheduler
from runtime.mvp_runtime.holdings import toss_account
from scripts import equity_perp_toss as ept

REPO_ROOT = Path(__file__).resolve().parents[1]
SATURDAY = "2026-12-19T03:00:00Z"
PRICE = "PRICE-SENTINEL"
SECRET = "client-secret-sentinel"
N = len(ept.SYMBOLS)
TICKERS = [ept.cash_ticker(s) for s in ept.SYMBOLS]


class _Response(io.BytesIO):
    def __init__(self, body: dict):
        super().__init__(json.dumps(body).encode("utf-8"))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(status: int, code: str = "") -> urllib.error.HTTPError:
    body = json.dumps({"error": {"code": code, "message": SECRET}}).encode()
    return urllib.error.HTTPError("https://toss.invalid", status, "error", {}, io.BytesIO(body))


def _days(newest: str, count: int) -> list[str]:
    """``count`` weekdays ending at ``newest``, newest first, stamped as Toss stamps a US daily bar."""
    day, out = datetime.date.fromisoformat(newest), []
    while len(out) < count:
        if day.weekday() < 5:
            out.append(f"{day.isoformat()}T14:00:00+09:00")
        day -= datetime.timedelta(days=1)
    return out


class _Toss:
    """A fake Toss for the three paths this run may use. ``unknown`` names are refused with 404
    ``stock-not-found`` (a batch holding one is refused whole when ``batch_rejects``); ``bars`` and
    ``newest`` override a name's daily bars; ``fail_at`` raises on the n-th GET (1-based)."""

    def __init__(self, *, unknown=(), batch_rejects=False, missing_from_batch=(), bars=None, newest=None,
                 odd=None, fail_at=None, default_newest="2026-12-18"):
        self.unknown, self.batch_rejects = set(unknown), batch_rejects
        self.missing_from_batch = set(missing_from_batch)
        self.bars, self.newest, self.odd = dict(bars or {}), dict(newest or {}), dict(odd or {})
        self.fail_at = dict(fail_at or {})
        self.default_newest = default_newest
        self.tokens = 0
        self.gets: list[str] = []

    def __call__(self, request, timeout=None):
        parsed = urllib.parse.urlparse(request.full_url)
        if parsed.path == toss_account.TOKEN_PATH:
            self.tokens += 1
            return _Response({"access_token": f"tok{self.tokens}", "expires_in": 86400})
        if parsed.path not in (toss_account.STOCKS_PATH, toss_account.CANDLES_PATH):
            raise AssertionError(f"request to a path this run may not use: {parsed.path}")
        self.gets.append(request.full_url)
        if len(self.gets) in self.fail_at:
            raise self.fail_at[len(self.gets)]
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path == toss_account.STOCKS_PATH:
            symbols = query["symbols"][0].split(",")
            if self.unknown & set(symbols) and (len(symbols) == 1 or self.batch_rejects):
                raise _http_error(404, "stock-not-found")
            return _Response({"result": [
                {"symbol": s, "market": "NASDAQ", "securityType": "FOREIGN_STOCK", "status": "ACTIVE",
                 **self.odd.get(s, {})}
                for s in symbols if s not in self.unknown and s not in self.missing_from_batch]})
        symbol = query["symbol"][0]
        assert query["interval"] == ["1d"] and query["count"] == [str(ept.BARS)]
        if symbol in self.unknown:
            raise _http_error(404, "stock-not-found")
        stamps = _days(self.newest.get(symbol, self.default_newest), self.bars.get(symbol, ept.BARS))
        return _Response({"result": {"candles": [
            {"timestamp": t, "openPrice": PRICE, "highPrice": PRICE, "lowPrice": PRICE, "closePrice": PRICE,
             "volume": PRICE} for t in stamps], "nextBefore": None}})


class _Clock:
    def __init__(self, step: float = 0.0):
        self.now, self.step, self.slept = 0.0, step, []

    def __call__(self) -> float:
        self.now += self.step
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class _Row:
    def __init__(self, next_run_at: str, kind: str = scheduler.KIND_HOLDINGS, enabled: bool = True):
        self.kind, self.next_run_at, self.enabled = kind, next_run_at, enabled


def _quiet():
    return [_Row("2026-12-19T03:33:00Z")], []


@pytest.fixture
def gate_open(monkeypatch):
    monkeypatch.setenv(toss_account.TOSS_ACCOUNT_ENV, toss_account.TOSS_ACCOUNT_ON)
    monkeypatch.setenv(toss_account.TOSS_CLIENT_ID_ENV, "client-id")
    monkeypatch.setenv(toss_account.TOSS_CLIENT_SECRET_ENV, SECRET)


def _run(monkeypatch, capsys, fake, *, argv=("count", "--run"), now=SATURDAY, schedule=_quiet, clock=None):
    monkeypatch.setattr(toss_account.urllib.request, "urlopen", fake)
    clock = clock or _Clock()
    code = ept.main(list(argv), now=lambda: now, schedule=schedule, clock=clock, sleep=clock.sleep)
    streams = capsys.readouterr()
    return code, streams.out, streams.err


def _cells(out: str) -> dict[str, str]:
    return dict(line.split(": ", 1) for line in out.strip().splitlines())


# -- the cross-section ---------------------------------------------------------------------------------


def test_the_names_are_the_91_fixed_on_2026_12_11():
    assert (len(ept.STOCKS), len(ept.ETFS), N, len(set(ept.SYMBOLS))) == (71, 20, 91, 91)
    assert ept.cash_ticker("PURRDAT") == "PURR" and ept.cash_ticker("AAPL") == "AAPL"
    assert len(set(TICKERS)) == N <= toss_account.STOCKS_PAGE_LIMIT        # one stock-info request holds them


@pytest.mark.parametrize("count, shown", [(0, "<=7"), (7, "<=7"), (8, "8"), (83, "83"), (84, ">=84"), (91, ">=84")])
def test_a_name_count_hides_both_ends(count, shown):
    assert ept.mask(count) == shown


# -- refusals come before any token ---------------------------------------------------------------------


def _in_flight():
    started = {"action": "started", "kind": scheduler.KIND_HOLDINGS, "schedule_run_id": "srun_1",
               "created_at": "2026-12-19T02:59:30Z"}
    return [_Row("2026-12-19T03:59:00Z")], [started]


def _unreadable():
    raise OSError("no schedule store here")


@pytest.mark.parametrize("now, schedule, name", [
    ("2026-12-18T03:00:00Z", _quiet, "NOT_WEEKEND_WINDOW"),          # a Friday
    ("2026-12-19T01:59:00Z", _quiet, "NOT_WEEKEND_WINDOW"),          # Saturday, before the US after-hours end
    ("2026-12-20T20:00:00Z", _quiet, "NOT_WEEKEND_WINDOW"),          # Sunday evening: Korea's Monday is near
    ("2026-12-19T08:00:00Z", lambda: ([_Row("2026-12-19T08:33:00Z")], []), "FACTORY_WINDOW"),
    (SATURDAY, lambda: ([_Row("2026-12-19T03:09:59Z")], []), "HOLDINGS_FIRE_SOON"),
    (SATURDAY, lambda: ([_Row("2026-12-19T02:58:00Z")], []), "HOLDINGS_FIRE_SOON"),    # overdue: it fires any second
    (SATURDAY, _in_flight, "HOLDINGS_FIRE_IN_FLIGHT"),
    (SATURDAY, _unreadable, "SCHEDULE_UNREADABLE"),
    (SATURDAY, lambda: ([], []), "NO_HOLDINGS_SCHEDULE"),            # a wrong state root reads as an empty schedule
    (SATURDAY, lambda: ([_Row("2026-12-19T03:33:00Z", enabled=False),
                         _Row("2026-12-19T03:33:00Z", kind="candle_archive")], []), "NO_HOLDINGS_SCHEDULE"),
])
def test_a_run_that_may_not_start_asks_toss_for_nothing(monkeypatch, capsys, gate_open, now, schedule, name):
    fake = _Toss()
    code, out, err = _run(monkeypatch, capsys, fake, now=now, schedule=schedule)
    assert code == ept.EXIT_REFUSED and name in _cells(out)["refused"].split(",")
    assert (fake.tokens, fake.gets) == (0, []) and not err
    assert not any(line.startswith("cell") for line in out.splitlines())


def test_a_closed_gate_is_a_refusal_not_a_request(monkeypatch, capsys):
    fake = _Toss()
    code, out, _ = _run(monkeypatch, capsys, fake)                       # MVP_TOSS_ACCOUNT unset: the inert feed
    assert code == ept.EXIT_REFUSED and "NOT_CONFIGURED" in _cells(out)["refused"]
    assert (fake.tokens, fake.gets) == (0, [])


def test_the_fire_margin_covers_the_whole_budget(monkeypatch, capsys, gate_open):
    edge = lambda: ([_Row("2026-12-19T03:10:00Z")], [])                  # exactly budget + quiet away  # noqa: E731
    code, _, _ = _run(monkeypatch, capsys, _Toss(), schedule=edge)
    assert code == ept.EXIT_OK and ept.RUN_BUDGET_SECONDS + ept.QUIET_BEFORE_FIRE_SECONDS == 600


def test_without_run_it_is_a_preflight_that_issues_no_token(monkeypatch, capsys, gate_open):
    fake = _Toss()
    code, out, err = _run(monkeypatch, capsys, fake, argv=("count",))
    assert code == ept.EXIT_OK and _cells(out)["mode"] == "preflight" and "preflight" in _cells(out)
    assert _cells(out)["holdings_fire_in_seconds"] == "1980"        # it read the schedule it was given
    assert (fake.tokens, fake.gets) == (0, []) and not err


def test_an_unknown_flag_is_usage_not_a_run(monkeypatch, capsys, gate_open):
    fake = _Toss()
    monkeypatch.setattr(toss_account.urllib.request, "urlopen", fake)
    with pytest.raises(SystemExit) as stop:
        ept.main(["count", "--force"], now=lambda: SATURDAY, schedule=_quiet)
    assert stop.value.code == ept.EXIT_USAGE and (fake.tokens, fake.gets) == (0, [])


# -- the count -----------------------------------------------------------------------------------------


def test_a_clean_run_sends_92_requests_at_the_pace_and_one_token(monkeypatch, capsys, gate_open):
    fake, clock = _Toss(), _Clock()
    code, out, err = _run(monkeypatch, capsys, fake, clock=clock)
    cells = _cells(out)
    assert code == ept.EXIT_OK and fake.tokens == 1 and len(fake.gets) == N + 1
    assert clock.slept == [ept.PACE_SECONDS] * N                        # two a second, none before the first
    assert [cells[k] for k in sorted(cells) if k.startswith("cell") and "cell6" not in k] == ["<=7"] * 5
    assert cells["cell6_requests"] == str(N + 1) and cells["next"] == "DOOR_REGISTRATION"
    assert all(urllib.parse.urlparse(u).path in (toss_account.STOCKS_PATH, toss_account.CANDLES_PATH) for u in fake.gets)
    assert err.startswith("TERMINAL ONLY") and "AAPL" in err


def test_no_price_and_no_name_reaches_the_summary_and_no_price_the_terminal(monkeypatch, capsys, gate_open):
    fake = _Toss(unknown={"AAPL"}, newest={"TSLA": "2026-12-01"}, bars={"NVDA": 40})
    _, out, err = _run(monkeypatch, capsys, fake)
    assert PRICE not in out and PRICE not in err and SECRET not in out + err
    words = set(out.replace(":", " ").replace(",", " ").split())
    assert not words & (set(ept.SYMBOLS) | set(TICKERS))                 # a name with a fact is a per-symbol line
    assert "exact: cell1_no_stock_info=1" in err and "NO_INFO" in err and "STALE" in err and "SHORT" in err


@pytest.mark.parametrize("unknown", [0, 3, 10])
def test_the_request_count_and_the_time_do_not_tell_how_many_names_are_missing(monkeypatch, capsys, gate_open, unknown):
    fake = _Toss(unknown=set(TICKERS[:unknown]), batch_rejects=True)
    code, out, _ = _run(monkeypatch, capsys, fake)
    cells = _cells(out)
    expected = N + 1 if unknown == 0 else 2 * N + 1                      # 92, or 183 whatever the number missing
    assert code == ept.EXIT_OK and len(fake.gets) == expected and cells["cell6_requests"] == str(expected)
    paced = (expected - 1) * ept.PACE_SECONDS                            # the fake answers at once
    assert cells["cell6_elapsed_seconds_rounded_up_to_10"] == str(int(math.ceil(paced / 10.0) * 10))
    assert cells["cell1_no_stock_info"] == ("<=7" if unknown <= 7 else str(unknown))
    assert cells["cell3_no_daily_bar_through_end_date"] == cells["cell1_no_stock_info"]
    assert cells["next"] == ("DOOR_REGISTRATION" if unknown <= 7 else "TELL_THOMAS_FIRST")


def test_a_name_the_batch_leaves_out_is_counted_without_asking_again(monkeypatch, capsys, gate_open):
    fake = _Toss(missing_from_batch=set(TICKERS[:9]))
    _, out, _ = _run(monkeypatch, capsys, fake)
    assert len(fake.gets) == N + 1 and _cells(out)["cell1_no_stock_info"] == "9"
    assert _cells(out)["next"] == "TELL_THOMAS_FIRST"


def test_bars_after_the_end_date_are_dropped_and_cell_4_counts_what_was_received(monkeypatch, capsys, gate_open):
    # Run a week after the end date: five newer sessions come back for every name. They are dropped for
    # cells 3 and 5; cell 4 counts bars RECEIVED, or every name would read as newly listed.
    late = {t: "2026-12-10" for t in TICKERS[:8]}                        # halted the day before the end date
    fresh = {t: 3 for t in TICKERS[8:17]}                                # listed three sessions ago: after the end date
    fake = _Toss(newest=late, bars=fresh, default_newest="2026-12-18")
    _, out, _ = _run(monkeypatch, capsys, fake)
    cells = _cells(out)
    assert cells[f"cell4_fewer_than_{ept.BARS}_daily_bars_received"] == "9"
    assert cells["cell3_no_daily_bar_through_end_date"] == "9"           # their three bars are all after it
    assert cells["cell5_newest_bar_date_differs"] == "8"


def test_a_name_that_is_not_a_plain_active_us_listing_is_counted(monkeypatch, capsys, gate_open):
    odd = {TICKERS[0]: {"market": "KOSPI"}, TICKERS[1]: {"status": "DELISTED"}, TICKERS[2]: {"securityType": "ETN"}}
    odd.update({t: {"market": "US_ETC"} for t in TICKERS[3:20]})         # a US market: not odd
    _, out, err = _run(monkeypatch, capsys, _Toss(odd=odd))
    assert _cells(out)["cell2_not_an_active_us_stock_or_etf"] == "<=7" and "cell2_not_an_active_us_stock_or_etf=3" in err


# -- stops: one token, nothing retried, the stop's name and no cell ---------------------------------------


def test_a_revoked_token_stops_the_run_without_a_second_token(monkeypatch, capsys, gate_open):
    fake = _Toss(fail_at={5: _http_error(401, "token-revoked")})
    code, out, err = _run(monkeypatch, capsys, fake)
    assert code == ept.EXIT_STOPPED and fake.tokens == 1 and len(fake.gets) == 5     # no reissue, no further GET
    assert out.strip().splitlines()[-1] == "stopped: TOKEN_REISSUE_REFUSED"
    assert not any(line.startswith(("cell", "next")) for line in out.splitlines()) and SECRET not in out + err


@pytest.mark.parametrize("failure, name", [
    (_http_error(429, "rate-limit-exceeded"), "TOSS_RATE_LIMITED_429"),
    (_http_error(403, "forbidden"), "TOSS_FORBIDDEN_403"),
    (_http_error(400, "invalid-symbol"), "TOSS_REJECTED_400"),
    (_http_error(404, "not-found"), "TOSS_REJECTED_404"),                # a 404 that is not stock-not-found
    (_http_error(401, "invalid-token"), "TOSS_REJECTED_401"),
    (_http_error(503), "TOSS_REJECTED_503"),
    (urllib.error.URLError("down"), "TOOL_TRANSPORT"),
])
def test_every_other_failure_stops_and_is_not_retried(monkeypatch, capsys, gate_open, failure, name):
    fake = _Toss(fail_at={30: failure})
    code, out, err = _run(monkeypatch, capsys, fake)
    assert code == ept.EXIT_STOPPED and fake.tokens == 1 and len(fake.gets) == 30
    lines = out.strip().splitlines()
    assert lines[-1] == f"stopped: {name}" and lines[:-1] == [
        "run: count", "mode: run", f"names: {N}", f"end_date: {ept.END_DATE}", "holdings_fire_in_seconds: 1980"]
    assert "request 30" in err                                           # where it stopped is terminal-only


def test_the_gate_is_checked_on_every_request(monkeypatch, capsys, gate_open):
    # The opt-in is withdrawn while the run is going: the feed's own check refuses the next request.
    fake = _Toss()
    real = fake.__call__

    def withdrawn_after_ten(request, timeout=None):
        answer = real(request, timeout)
        if len(fake.gets) == 10:
            monkeypatch.delenv(toss_account.TOSS_ACCOUNT_ENV)
        return answer

    code, out, _ = _run(monkeypatch, capsys, withdrawn_after_ten)
    assert code == ept.EXIT_STOPPED and (fake.tokens, len(fake.gets)) == (1, 10)
    assert out.strip().splitlines()[-1].startswith("stopped: ") and "cell" not in out


def test_a_failure_with_no_name_still_stops_with_one(monkeypatch, capsys, gate_open):
    fake = _Toss(fail_at={7: ConnectionResetError("reset")})
    code, out, err = _run(monkeypatch, capsys, fake)
    assert code == ept.EXIT_STOPPED and (fake.tokens, len(fake.gets)) == (1, 7)
    assert out.strip().splitlines()[-1] == "stopped: UNEXPECTED" and "ConnectionResetError" in err


def test_a_slow_run_stops_at_its_budget(monkeypatch, capsys, gate_open):
    fake = _Toss()
    code, out, _ = _run(monkeypatch, capsys, fake, clock=_Clock(step=20.0))          # every look at the clock costs 20 s
    assert code == ept.EXIT_STOPPED and out.strip().splitlines()[-1] == "stopped: RUN_BUDGET_SPENT"
    assert 0 < len(fake.gets) < N


def test_a_daily_bar_without_a_readable_date_stops_the_run(monkeypatch, capsys, gate_open):
    fake = _Toss()
    real = fake.__call__

    def broken(request, timeout=None):
        if toss_account.CANDLES_PATH in request.full_url:
            fake.gets.append(request.full_url)
            return _Response({"result": {"candles": [{"timestamp": "yesterday"}]}})
        return real(request, timeout)

    code, out, _ = _run(monkeypatch, capsys, broken)
    assert code == ept.EXIT_STOPPED and out.strip().splitlines()[-1] == "stopped: MALFORMED_CANDLE_TIMESTAMP"


# -- the handed form and the rule that names this script ---------------------------------------------------


def test_the_script_runs_from_standard_input_and_refuses_without_the_gate():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MVP_", "TOSS_"))}
    env["PYTHONIOENCODING"] = "utf-8"
    with open(REPO_ROOT / "scripts" / "equity_perp_toss.py", "rb") as script:
        done = subprocess.run([sys.executable, "-", "count", "--run"], stdin=script, capture_output=True,
                              cwd=REPO_ROOT, env=env, timeout=120)
    out = done.stdout.decode("utf-8")
    assert done.returncode == ept.EXIT_REFUSED, done.stderr.decode("utf-8", "replace")
    assert "NOT_CONFIGURED" in _cells(out)["refused"] and "cell" not in out


def test_the_rule_names_this_script_and_its_registration():
    rules = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    start = rules.index("**Toss information reaches Claude through one more surface")
    line = rules[start:rules.index("\n- **", start)]
    for named in ("scripts/equity_perp_toss.py", "docs/history/2026-12-13-equity-perp-toss-research.md"):
        assert named in line and (REPO_ROOT / named).is_file()
    assert "no account" in line and "Claude never runs it" in line


# -- the pull's pieces: a draft wired to no run (the research record's loop doc, PR #1474) -------------------------------------------------


UTC = datetime.timezone.utc
KST = datetime.timezone(datetime.timedelta(hours=9))


def _utc(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text).astimezone(UTC)


def test_no_run_reaches_the_pull_pieces(monkeypatch, gate_open):
    fake = _Toss()
    monkeypatch.setattr(toss_account.urllib.request, "urlopen", fake)
    with pytest.raises(SystemExit) as stop:
        ept.main(["pull", "--run"], now=lambda: SATURDAY, schedule=_quiet)
    assert stop.value.code == ept.EXIT_USAGE and (fake.tokens, fake.gets) == (0, [])


# New York's sessions in UTC, as the host's tzdata gave them on 2026-12-14 and 2026-12-15 (the script itself
# carries fixed offsets, because the container's tzdata is not known).
@pytest.mark.parametrize("day, opens, closes", [
    ("2026-03-06", "2026-03-06T14:30:00+00:00", "2026-03-06T21:00:00+00:00"),   # the last Friday on UTC-5
    ("2026-03-09", "2026-03-09T13:30:00+00:00", "2026-03-09T20:00:00+00:00"),   # the first Monday on UTC-4
    ("2026-10-30", "2026-10-30T13:30:00+00:00", "2026-10-30T20:00:00+00:00"),
    ("2026-11-02", "2026-11-02T14:30:00+00:00", "2026-11-02T21:00:00+00:00"),
    ("2026-11-27", "2026-11-27T14:30:00+00:00", "2026-11-27T18:00:00+00:00"),   # closes at 13:00 New York
    ("2025-11-24", "2025-11-24T14:30:00+00:00", "2025-11-24T21:00:00+00:00"),   # the held span's first day
    ("2025-11-28", "2025-11-28T14:30:00+00:00", "2025-11-28T18:00:00+00:00"),   # 13:00, ICE's 2024 release
    ("2025-12-24", "2025-12-24T14:30:00+00:00", "2025-12-24T18:00:00+00:00"),
    ("2025-12-31", "2025-12-31T14:30:00+00:00", "2025-12-31T21:00:00+00:00"),
])
def test_a_regular_session_in_utc(day, opens, closes):
    assert ept.regular_session(day) == (_utc(opens), _utc(closes))


@pytest.mark.parametrize("day", ["2026-07-03", "2026-11-26", "2026-04-03", "2026-12-19", "2026-12-20",
                                 "2025-11-27", "2025-12-25", "2025-11-29"])
def test_a_holiday_or_a_weekend_has_no_session(day):
    assert ept.regular_session(day) is None and ept.hour_ends(day) == []


@pytest.mark.parametrize("day", ["2027-01-04", "2025-11-21", "2025-11-23", "2024-12-31"])
def test_the_calendar_holds_its_span_only(day):
    with pytest.raises(ept.Stopped) as stop:
        ept.regular_session(day)
    assert stop.value.name == "CALENDAR_DAY_NOT_HELD"


@pytest.mark.parametrize("day, first, last, count", [
    ("2026-03-06", "15:00", "21:00", 7), ("2026-03-09", "14:00", "20:00", 7), ("2026-11-27", "15:00", "18:00", 4)])
def test_the_hour_ends_inside_a_session(day, first, last, count):
    points = ept.hour_ends(day)
    assert len(points) == count and points[0] == _utc(f"{day}T{first}:00+00:00")
    assert points[-1] == _utc(f"{day}T{last}:00+00:00")


def test_a_minute_bar_time_needs_its_offset():
    assert ept.bar_time({"timestamp": "2026-03-25T09:32:00+09:00"}, "x") == _utc("2026-03-25T00:32:00+00:00")
    for raw, name in (("2026-03-25T09:32:00", "TIMESTAMP_WITHOUT_OFFSET"), ("soon", "MALFORMED_CANDLE_TIMESTAMP"),
                      (None, "MALFORMED_CANDLE_TIMESTAMP")):
        with pytest.raises(ept.Stopped) as stop:
            ept.bar_time({"timestamp": raw}, "x")
        assert stop.value.name == name


def test_the_minute_query_writes_adjusted_and_has_no_default_for_it():
    with pytest.raises(TypeError):
        ept.minute_params("AAPL", "2026-03-06T21:00:00+00:00")                  # type: ignore[call-arg]
    assert ept.minute_params("AAPL", "b", adjusted=False) == {
        "symbol": "AAPL", "interval": "1m", "count": "200", "before": "b", "adjusted": "false"}
    assert ept.minute_params("AAPL", "b", adjusted=True)["adjusted"] == "true"


class _Minutes:
    """A fake candle source for one name: minute bars stamped at their end, written in Korean time, newest
    first. ``overlap`` makes ``nextBefore`` the oldest bar's own time (Toss's example); otherwise a minute
    before it. ``gaps`` are minutes with no trade, so no bar."""

    def __init__(self, first: str, last: str, *, overlap: bool, gaps=()):
        start, end = _utc(first), _utc(last)
        self.times = []
        while end >= start:
            if end not in {_utc(g) for g in gaps}:
                self.times.append(end)
            end -= datetime.timedelta(minutes=1)
        self.overlap, self.asked = overlap, []

    def __call__(self, before: str):
        self.asked.append(before)
        upper = datetime.datetime.fromisoformat(before)
        page = [t for t in self.times if t <= upper][:ept.MINUTE_PAGE]
        oldest = page[-1] if page else None
        more = oldest is not None and any(t < oldest for t in self.times)
        following = (oldest if self.overlap else oldest - datetime.timedelta(minutes=1)) if more else None
        return {"candles": [{"timestamp": t.astimezone(KST).isoformat(), "closePrice": PRICE} for t in page],
                "nextBefore": following.astimezone(KST).isoformat() if following else None}


@pytest.mark.parametrize("overlap", [True, False])
def test_one_session_is_paged_back_from_its_close_and_each_minute_kept_once(overlap):
    opens, closes = ept.regular_session("2026-03-06")
    # pre-market and after-hours minutes are on offer too; only open < time <= close comes back
    source = _Minutes("2026-03-06T12:00:00+00:00", "2026-03-06T23:00:00+00:00", overlap=overlap,
                      gaps=("2026-03-06T16:07:00+00:00", "2026-03-06T20:00:00+00:00"))
    bars = ept.session_minute_bars(source, opens=opens, closes=closes, what="AAPL")
    times = [ept.bar_time(b, "x") for b in bars]
    assert len(times) == 390 - 2 == len(set(times)) and times == sorted(times, reverse=True)
    assert times[0] == closes and times[-1] == opens + datetime.timedelta(minutes=1)
    assert source.asked[0] == closes.isoformat() and len(source.asked) == 2   # two pages hold a session


def test_the_bar_kept_for_a_point_is_the_minute_that_ends_at_it():
    opens, closes = ept.regular_session("2026-03-06")
    source = _Minutes("2026-03-06T14:31:00+00:00", "2026-03-06T21:00:00+00:00", overlap=True,
                      gaps=("2026-03-06T17:00:00+00:00",))                     # nothing traded in 16:59-17:00
    bars = ept.session_minute_bars(source, opens=opens, closes=closes, what="AAPL")
    kept = ept.point_bars(bars, ept.hour_ends("2026-03-06"), "AAPL")
    assert sorted(kept) == [_utc(f"2026-03-06T{h}:00:00+00:00") for h in (15, 16, 18, 19, 20, 21)]
    assert all(ept.bar_time(bar, "x") == point for point, bar in kept.items())


def _pages(*pages):
    answers = list(pages)
    return lambda before: answers.pop(0)


def _bar(text: str) -> dict:
    return {"timestamp": text, "closePrice": PRICE}


@pytest.mark.parametrize("pages, name", [
    (({"candles": [_bar("2026-03-07T05:00:00+09:00"), _bar("2026-03-07T05:59:00+09:00")],
       "nextBefore": "2026-03-07T04:00:00+09:00"},), "CANDLES_NOT_NEWEST_FIRST"),
    (({"candles": [_bar("2026-03-07T06:01:00+09:00")], "nextBefore": None},), "CANDLE_AFTER_BEFORE"),
    (({"candles": [_bar("2026-03-07T06:00:00+09:00")], "nextBefore": "2026-03-07T06:00:00+09:00"},),
     "NEXT_BEFORE_DID_NOT_MOVE_BACK"),
    (({"candles": [_bar("2026-03-07T06:00:00+09:00"), _bar("2026-03-07T05:59:00+09:00")],
       "nextBefore": "2026-03-07T05:59:00+09:00"},
      {"candles": [_bar("2026-03-07T05:59:00+09:00")], "nextBefore": "2026-03-07T05:59:00+09:00"}),
     "PAGE_DID_NOT_ADVANCE"),
    (({"candles": "none"},), "MALFORMED_CANDLE_PAGE"),
])
def test_a_page_that_does_not_move_back_in_order_stops_instead_of_asking_again(pages, name):
    opens, closes = ept.regular_session("2026-03-06")                          # closes 21:00Z = 06:00 Korean time
    with pytest.raises(ept.Stopped) as stop:
        ept.session_minute_bars(_pages(*pages), opens=opens, closes=closes, what="AAPL")
    assert stop.value.name == name


def test_an_absent_name_is_none_not_an_empty_session():
    opens, closes = ept.regular_session("2026-03-06")
    assert ept.session_minute_bars(lambda before: None, opens=opens, closes=closes, what="AAPL") is None


def test_absent_after_the_first_page_stops_instead_of_dropping_what_came():
    opens, closes = ept.regular_session("2026-03-06")
    first = {"candles": [_bar("2026-03-07T06:00:00+09:00"), _bar("2026-03-07T05:59:00+09:00")],
             "nextBefore": "2026-03-07T05:59:00+09:00"}
    with pytest.raises(ept.Stopped) as stop:
        ept.session_minute_bars(_pages(first, None), opens=opens, closes=closes, what="AAPL")
    assert stop.value.name == "ABSENT_AFTER_FIRST_PAGE"


def _funding(symbol: str, rows: int = 3) -> bytes:
    return b"".join(json.dumps({"coin": symbol, "fundingRate": PRICE, "premium": PRICE,
                                "time": 1767225600000 + 3600000 * i}).encode() + b"\n" for i in range(rows))


def _bundle(files: dict[str, bytes], *, extra=(), directory=None) -> io.BytesIO:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as out:
        for name, body in list(files.items()) + list(extra):
            info = tarfile.TarInfo(name)
            info.size = len(body)
            out.addfile(info, io.BytesIO(body))
        if directory:
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            out.addfile(info)
    raw.seek(0)
    return raw


FUND = {"xyz:AAPL": _funding("xyz:AAPL"), "xyz:SP500": _funding("xyz:SP500", 5)}
FUND_HASH = {s: hashlib.sha256(b).hexdigest() for s, b in FUND.items()}


def test_the_bundle_is_read_whole_and_checked_against_the_fetch_hashes(tmp_path):
    from scripts.research import fetch_hyperliquid_funding as fetch
    for symbol, body in FUND.items():
        path = fetch.funding_path(tmp_path, symbol)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    record = fetch.count(tmp_path, symbols=sorted(FUND), say=lambda line: None)
    assert {s: c["sha256"] for s, c in record["symbols"].items()} == FUND_HASH       # the same hash as the fetch's
    assert record["combined_sha256"] == ept.combined_funding_hash(FUND_HASH)
    got = ept.read_funding_bundle(_bundle({ept.funding_file(s): b for s, b in FUND.items()}), FUND_HASH,
                                  combined=record["combined_sha256"])
    assert got == FUND


@pytest.mark.parametrize("files, extra, directory, combined, name", [
    ({"xyz__AAPL.jsonl": FUND["xyz:AAPL"]}, (), None, None, "BUNDLE_MEMBER_MISSING"),
    ({"xyz__AAPL.jsonl": FUND["xyz:AAPL"], "xyz__SP500.jsonl": b"altered\n"}, (), None, None, "BUNDLE_HASH_MISMATCH"),
    ({"xyz__AAPL.jsonl": FUND["xyz:AAPL"], "xyz__SP500.jsonl": FUND["xyz:SP500"]},
     (("xyz__TSLA.jsonl", b"{}\n"),), None, None, "BUNDLE_UNEXPECTED_MEMBER"),
    ({"xyz__AAPL.jsonl": FUND["xyz:AAPL"], "xyz__SP500.jsonl": FUND["xyz:SP500"]},
     (("xyz__AAPL.jsonl", FUND["xyz:AAPL"]),), None, None, "BUNDLE_DUPLICATE_MEMBER"),
    ({"xyz__AAPL.jsonl": FUND["xyz:AAPL"]}, (), "xyz__SP500.jsonl", None, "BUNDLE_MEMBER_NOT_A_FILE"),
    ({"xyz__AAPL.jsonl": FUND["xyz:AAPL"], "xyz__SP500.jsonl": FUND["xyz:SP500"]}, (), None, "0" * 64,
     "BUNDLE_COMBINED_HASH_MISMATCH"),
])
def test_a_bundle_that_is_not_exactly_the_expected_files_stops(files, extra, directory, combined, name):
    with pytest.raises(ept.Stopped) as stop:
        ept.read_funding_bundle(_bundle(files, extra=extra, directory=directory), FUND_HASH, combined=combined)
    assert stop.value.name == name


def test_bytes_that_are_not_a_bundle_stop():
    with pytest.raises(ept.Stopped) as stop:
        ept.read_funding_bundle(io.BytesIO(b"not a tar stream at all" * 40), FUND_HASH)
    assert stop.value.name == "BUNDLE_UNREADABLE"


# -- the door's arithmetic (a draft wired to no run) ----------------------------------------------------------
# Expected values are counted by hand on small invented cases; where the record already has the arithmetic
# (`signal_lab.rank_correlation`, `strategy_ladder._capped`, `basket_search._beta`) the draft is held equal to it.

def test_no_run_reaches_the_door(monkeypatch, gate_open):
    fake = _Toss()
    monkeypatch.setattr(toss_account.urllib.request, "urlopen", fake)
    with pytest.raises(SystemExit) as stop:
        ept.main(["door", "--run"], now=lambda: SATURDAY, schedule=_quiet)
    assert stop.value.code == ept.EXIT_USAGE and (fake.tokens, fake.gets) == (0, [])


def test_the_door_constants_are_the_records_numbers():
    assert ept.DOOR_MIN_NAMES == 8 and ept.PERSISTENCE_LAGS == (1, 5, 20) and ept.PERSISTENCE_LINE == 0.5
    assert ept.SIDE_CAP == 0.4 and (ept.VOL_WINDOW, ept.VOL_MIN_RETURNS) == (30, 20)
    assert math.isclose(ept.GAP_LINE, 0.00378) and ept.GAP_SHARE_FLOOR == 0.5
    assert ept.TAU == 0.00945 and ept.UNIT_COST == 0.000946 and ept.JUMP_MULTIPLE == 3
    assert (ept.CELL_MIN_NAMES, ept.CELL_MIN_SESSIONS, ept.DOOR_MIN_SESSIONS) == (8, 15, 60)
    assert ept.TURNOVER_BAND == (0.8, 1.25) and ept.TURNOVER_CONTROLS == 20


@pytest.mark.parametrize("pairs, expected", [
    ([(1, 1), (2, 2), (3, 3)], 1.0), ([(1, 3), (2, 2), (3, 1)], -1.0), ([(1, 5), (1, 5), (2, 5)], None)])
def test_rank_corr_by_hand(pairs, expected):
    got = ept.rank_corr(pairs)
    assert got == expected if expected is None else math.isclose(got, expected)


def test_rank_corr_is_the_records():
    from scripts.research import signal_lab
    for pairs in ([(1, 2), (2, 2), (3, 1), (4, 7), (5, 7)], [(0.3, -1), (0.1, 4), (0.2, 4), (0.2, 0), (0.9, 2)]):
        assert math.isclose(ept.rank_corr(pairs), signal_lab.rank_correlation(pairs))


def test_capped_by_hand_and_as_the_records():
    got = ept.capped({"a": 6, "b": 2, "c": 1, "d": 1}, 0.4)
    assert {k: round(v, 12) for k, v in got.items()} == {"a": 0.4, "b": 0.3, "c": 0.15, "d": 0.15}
    assert ept.capped({"a": 1, "b": 9}, 0.4) == {"a": 0.5, "b": 0.5}   # two names cannot meet 40%: equal
    from scripts.research import strategy_ladder
    scores = {f"s{k}": 1 + (k * 7919 % 13) for k in range(14)}
    assert ept.capped(scores, strategy_ladder.NAME_CAP) == pytest.approx(strategy_ladder._capped(scores))


def _nine(vols=None):
    names = [f"N{k}" for k in range(9)]
    return ({n: k / 1000 for k, n in enumerate(names)}, vols or dict.fromkeys(names, 0.02), dict.fromkeys(names, 1.0))


def test_side_weights_split_at_the_middle_by_inverse_volatility():
    gaps, vols, betas = _nine()
    out = ept.side_weights(gaps, vols, betas, middle_name="out")
    assert out == pytest.approx({**{f"N{k}": 0.25 for k in range(4)}, **{f"N{k}": -0.25 for k in range(5, 9)}})
    assert ept.side_weights(gaps, vols, betas, middle_name="long")["N4"] == pytest.approx(0.2)
    assert ept.side_weights(gaps, vols, betas, middle_name="short")["N4"] == pytest.approx(-0.2)
    vols = {**vols, "N3": 0.04}                      # the bought side's scores 50,50,50,25 of 175
    out = ept.side_weights(gaps, vols, betas, middle_name="out")
    assert out["N0"] == pytest.approx(2 / 7) and out["N3"] == pytest.approx(1 / 7)
    with pytest.raises(ValueError):
        ept.side_weights(gaps, vols, betas, middle_name="middle")


def test_side_weights_holds_under_eight_usable_names():
    gaps, vols, betas = _nine()
    betas["N0"] = None                               # no beta: not held (§340.4)
    vols["N1"] = None
    assert ept.side_weights(gaps, vols, betas, middle_name="out") is None


def test_period_rule_reads_the_records_invented_examples():
    assert ept.period_rule(0.54, 0.51, 0.48) == "STOP_STANDING"       # §337.3: 0.89 after dividing
    assert ept.period_rule(0.56, 0.23, 0.008) == "DAILY"              # §337.3: 0.41 and 0.014
    assert ept.period_rule(0.6, 0.4, 0.1) == "WEEKLY"
    assert ept.period_rule(0.4, 0.4, 0.4) == "STOP_P1"
    assert ept.period_rule(-0.2, 0.3, 0.3) == "STOP_P1"               # step 1 before any division
    assert ept.period_rule(0.0, 0.0, 0.0) == "STOP_P1"
    assert ept.period_rule(0.7, None, 0.1) == "STOP_UNCOUNTABLE"


def test_persistence_pairs_the_same_clock_lag_sessions_later():
    names = [f"N{k}" for k in range(8)]
    up = {n: k for k, n in enumerate(names)}
    down = {n: -k for k, n in enumerate(names)}
    sessions = ["2026-03-02", "2026-03-03", "2026-03-04"]
    points = [(s, "10:00") for s in sessions] + [("2026-03-03", "11:00")]
    gaps = [up, up, down, {n: up[n] for n in names[:7]}]
    one = ept.persistence(points, gaps, sessions, 1)
    assert (one["value"], one["counted"], one["short"], one["sessions"]) == (0.0, 2, 0, 2)
    two = ept.persistence(points, gaps, sessions, 2)
    assert (two["value"], two["counted"]) == (-1.0, 1)
    short = ept.persistence([("2026-03-02", "10:00"), ("2026-03-03", "10:00")], [up, gaps[3]], sessions[:2], 1)
    assert (short["value"], short["short"]) == (None, 1)


def test_session_returns_end_before_the_points_session():
    sessions = [f"2026-03-{d:02d}" for d in (2, 3, 4, 5, 6)]
    closes = dict(zip(sessions, (100.0, 110.0, 99.0, 50.0, 1.0)))
    assert ept.session_returns(closes, sessions, 3) == pytest.approx({"2026-03-03": 0.1, "2026-03-04": -0.1})
    moved = {**closes, "2026-03-05": 7.0}            # the point's own session moves: nothing it reads changes
    assert ept.session_returns(moved, sessions, 3) == ept.session_returns(closes, sessions, 3)
    del closes["2026-03-03"]                         # a return needs both closes
    assert ept.session_returns(closes, sessions, 3) == {}


def test_volatility_and_beta_need_twenty_returns():
    ref = {f"d{k}": (k % 5 - 2) / 100 for k in range(20)}
    assert ept.volatility(dict(list(ref.items())[:19])) is None
    assert ept.volatility(ref) == pytest.approx(statistics_stdev(list(ref.values())))
    assert ept.beta({d: 2 * r for d, r in ref.items()}, ref) == pytest.approx(2.0)
    assert ept.beta({d: 2 * r for d, r in list(ref.items())[:19]}, ref) is None


def statistics_stdev(values):
    import statistics
    return statistics.stdev(values)


def test_gap_spread_and_gap_line_by_hand():
    book = {"a": 0.5, "b": 0.5, "c": -0.5, "d": -0.5}
    assert ept.gap_spread(book, {"a": 0.0, "b": 0.002, "c": 0.01, "d": 0.006}) == pytest.approx(0.007)
    assert ept.gap_spread(book, {"a": 0.0, "b": 0.002, "d": 0.006}) == pytest.approx(0.005)  # c absent
    assert ept.gap_spread(book, {"c": 0.01, "d": 0.006}) is None                              # a side empty
    flat = {"a": 0.0, "b": 0.0, "c": 0.0, "d": 0.0}
    wide = {"a": 0.0, "b": 0.0, "c": 0.005, "d": 0.005}
    points = [("2026-03-02", "10:00"), ("2026-03-02", "11:00"), ("2026-03-02", "12:00")]
    line = ept.gap_line(points, [flat, wide, flat], lambda i: book)
    # point 0 is measured on point 1 (0.5% > 37.8 bp), point 1 on point 2 (0), point 2 is the session's last
    assert (line["share"], line["share_on_own_point"], line["counted"]) == (0.5, 0.5, 2)
    assert line["stop"] is False and line["by_month"] == {"2026-03": "FLOOR"}
    assert ept.gap_line(points, [flat, flat, wide], lambda i: book)["share"] == 0.5     # point 1 on point 2
    assert ept.gap_line(points, [flat, flat, flat], lambda i: book)["stop"] is True


def test_book_sigma_and_scale():
    days = [f"d{k}" for k in range(20)]
    r = {d: (k % 4 - 1.5) / 100 for k, d in enumerate(days)}
    sigma = ept.book_sigma({"a": 1.0, "b": -1.0}, 0.0, {"a": r, "b": dict.fromkeys(days, 0.0)}, {})
    assert sigma == pytest.approx(statistics_stdev([v / 2 for v in r.values()]))
    ref = {d: 0.01 if k % 2 else -0.01 for k, d in enumerate(days)}
    hedged = ept.book_sigma({"a": 1.0}, 0.5, {"a": r}, ref)
    assert hedged == pytest.approx(statistics_stdev([(r[d] + 0.5 * ref[d]) / 2 for d in days]))
    short = ept.book_sigma({"a": 1.0, "b": -1.0}, 0.0, {"a": r, "b": {d: 0.0 for d in days[1:]}}, {})
    assert short is None                              # 19 shared sessions
    assert ept.scale(0.0189, 1.0, sigma_missing="hold") == pytest.approx(0.5)
    assert ept.scale(0.005, 0.3, sigma_missing="hold") == 1.0
    assert ept.scale(None, 0.3, sigma_missing="hold") == 0.3 and ept.scale(None, 0.3, sigma_missing="one") == 1.0
    with pytest.raises(ValueError):
        ept.scale(None, 0.3, sigma_missing="zero")


def test_control_scores_and_turnover():
    same = ept.control_scores(["a", "b"], 0.6, 5, seed="s", book=0)
    assert same == ept.control_scores(["a", "b"], 0.6, 5, seed="s", book=0)
    assert same != ept.control_scores(["a", "b"], 0.6, 5, seed="s", book=1)
    frozen = ept.control_scores(["a"], 1.0, 4, seed="s", book=0)
    assert len({row["a"] for row in frozen}) == 1     # ρ = 1 never moves
    a, b = {"x": 0.5, "y": -0.5}, {"x": 0.25, "z": 0.25, "y": -0.5}
    assert ept.turnover([a, None, b]) == pytest.approx((0 + 0.5) / 2)
    assert ept.turnover([None, a]) is None


def test_the_door_reads_premium_and_time_only():
    rows = [{"coin": "xyz:A", "fundingRate": "0.0001", "premium": "0.0003", "time": 1},
            {"coin": "xyz:A", "fundingRate": "0.0002", "premium": "-0.0001", "time": 2}]
    body = "\n".join(json.dumps(r) for r in rows).encode()
    broken = "\n".join(json.dumps({**r, "fundingRate": "not a number"}) for r in rows).encode()
    gone = "\n".join(json.dumps({k: v for k, v in r.items() if k != "fundingRate"}) for r in rows).encode()
    assert ept.premium_rows(body) == ept.premium_rows(broken) == ept.premium_rows(gone) == {1: 0.0003, 2: -0.0001}


def test_decision_points_set_two_points_before_the_last():
    clocks = ["10:00", "11:00", "12:00", "13:00", "14:00", "15:00", "16:00"]
    points = [("2026-03-02", c) for c in clocks] + [("2026-03-03", c) for c in clocks[:4]]   # 03-03: short day
    assert ept.decision_points(points, "DAILY", clock="14:00", weekday=None) == [4]
    assert ept.decision_points(points, "DAILY", clock="11:00", weekday=None) == [1, 8]
    assert ept.decision_points(points, "DAILY", clock="15:00", weekday=None) == []
    assert ept.decision_points(points, "WEEKLY", clock="11:00", weekday=2) == [8]     # 03-03 is a Tuesday


def _panel(kind: str, sessions_n: int = 90, names_n: int = 24, cash_vol: float = 0.02):
    """An invented panel: ``kind`` "standing" (each name's gap fixed), "fresh" (new every session), "daily"
    or "weekly" (each name's gap an AR(1) across sessions at ρ 0.8 or 0.9). Cash closes drift at random."""
    import random
    rng = random.Random(kind)
    names = [f"N{k:02d}" for k in range(names_n)]
    start = datetime.date(2026, 1, 5)
    days = [start + datetime.timedelta(days=k) for k in range(sessions_n * 2) if (start + datetime.timedelta(days=k)).weekday() < 5]
    sessions = [d.isoformat() for d in days[:sessions_n]]
    closes = {n: {} for n in names}
    reference = {}
    for n in names:
        price = 100.0
        for s in sessions:
            price *= 1 + rng.gauss(0, cash_vol)
            closes[n][s] = price
    price = 100.0
    for s in sessions:
        price *= 1 + rng.gauss(0, 0.01)
        reference[s] = price
    level = {n: rng.gauss(0, 0.004) for n in names}
    points, gaps, trades, premium = [], [], [], []
    for s in sessions:
        if kind == "fresh":
            level = {n: rng.gauss(0, 0.004) for n in names}
        elif kind in ("daily", "weekly"):
            rho = 0.8 if kind == "daily" else 0.9
            level = {n: rho * v + math.sqrt(1 - rho * rho) * rng.gauss(0, 0.004) for n, v in level.items()}
        for c in ("10:00", "11:00", "12:00", "13:00", "14:00", "15:00", "16:00"):
            points.append((s, c))
            gaps.append({n: level[n] + rng.gauss(0, 0.0002) for n in names})
            trades.append({n: rng.randint(0, 40) for n in names})
            premium.append({n: level[n] / 2 for n in names})
    return dict(points=points, gaps=gaps, sessions=sessions, closes=closes, reference=reference,
                bridge=set(range(len(points) // 2, len(points))), trades=trades, premium=premium,
                groups={"g1": {"N00": 1.0, "N01": 1.0}, "g2": {"N02": 1.0, "N03": -1.0}}, cash_names=set(ept.SYMBOLS),
                middle_name="out", clock="11:00", weekday=3, sigma_missing="hold", seed="invented",
                band_floor_sessions=60)


def test_an_inverse_fund_adds_when_it_stands_opposite():
    panel = _panel("daily")
    flipped = {**panel, "groups": {"g": {"N02": 1.0, "N03": 1.0}}}
    signed = {**panel, "groups": {"g": {"N02": 1.0, "N03": -1.0}}}
    a, b = ept.door(**flipped)["same_bet"], ept.door(**signed)["same_bet"]
    assert a["group_net_mean_abs"] != b["group_net_mean_abs"] and a["side_corr_mean"] == b["side_corr_mean"]


def test_the_door_stops_on_too_few_sessions_and_shows_no_line():
    out = ept.door(**_panel("standing", sessions_n=40))
    assert out["stops"] == ["STOP_DOOR_DAYS"] and set(out) == {"stops", "sessions"}


def test_the_door_on_a_standing_panel():
    out = ept.door(**_panel("standing"))
    assert out["period"] == "STOP_STANDING" and out["stops"][0] == "STOP_STANDING"
    assert "size" not in out and "turnover" not in out          # no period, so no setting to size


def test_the_door_on_a_fresh_panel():
    out = ept.door(**_panel("fresh"))
    assert out["persistence"]["p1"]["value"] < 0.5 and out["stops"][0] == "STOP_P1"


def test_the_door_on_a_daily_panel_fills_every_cell_and_names_no_one():
    panel = _panel("daily")
    out = ept.door(**panel)
    assert out["period"] == "DAILY", out["persistence"]
    for key in ("gap_line", "premium", "stale", "size", "bridge", "same_bet", "jumps", "turnover", "intraday"):
        assert key in out
    assert out["size"]["share_below_one"] is not None and out["turnover"]["ratio"] is not None
    assert out["bridge"]["with"]["settings"] > 0 and out["bridge"]["without"]["settings"] > 0
    assert out["no_toss_bars"] == "<=7" and out["stops"] == []
    text = json.dumps(out)
    assert not any(name in text for name in panel["closes"])       # pooled numbers only
    assert ept.door(**panel) == out                                 # one panel, one answer


def test_the_door_does_not_look_ahead():
    """The last session's closes end no window a setting reads (each window ends before its point's session),
    so moving them moves nothing but the jump cell, which reads the day a held book lived through."""
    panel = _panel("daily")
    before = ept.door(**panel)
    last = panel["sessions"][-1]
    for n in panel["closes"]:
        panel["closes"][n][last] *= 3
    panel["reference"][last] *= 3
    after = ept.door(**panel)
    for key in ("persistence", "period", "gap_line", "size", "bridge", "same_bet", "turnover", "premium"):
        assert before[key] == after[key], key
    assert before["jumps"] != after["jumps"]


def test_the_door_on_a_weekly_panel():
    """ρ 0.9 a session: p5/p1 near 0.66 and p20/p1 near 0.14 [by hand: 0.9^4, 0.9^19], so the rule says weekly.
    A weekly book sets on about one session in five. The band's floor counts the sessions it was held (Thomas
    2026-12-15, §381), so 60 is met on this span; the monthly size cells still meet their floor of 15 never."""
    panel = _panel("weekly", sessions_n=150)
    out = ept.door(**panel)
    assert out["period"] == "WEEKLY", out["persistence"]
    asked_points = ept.decision_points(panel["points"], "WEEKLY", clock="11:00", weekday=3)
    asked = len(asked_points)
    assert 0 < out["turnover"]["settings"] < asked                     # the first weeks wait for 20 returns
    assert out["turnover"]["settings"] < 60 <= out["turnover"]["held_sessions"]
    assert isinstance(out["turnover"]["ratio"], float) and "STOP_DOOR_DAYS" not in out["stops"]
    assert set(out["size"]["by_month_quartiles"].values()) == {"FLOOR"}    # four or five settings a month
    # 24 names never fall under eight, so once the cash windows are ready every asked week sets: the first
    # book is the (asked - settings)th asked point, and it is held from its session to the span's end
    first = panel["points"][asked_points[asked - out["turnover"]["settings"]]][0]
    assert out["turnover"]["held_sessions"] == len(panel["sessions"]) - panel["sessions"].index(first)
    short = ept.door(**{**panel, "band_floor_sessions": out["turnover"]["held_sessions"] + 1})
    assert short["turnover"]["ratio"] == "UNCOUNTABLE" and "STOP_DOOR_DAYS" in short["stops"]


def test_the_no_toss_count_is_masked():
    panel = _panel("daily")
    some = set(ept.SYMBOLS[:60])
    assert ept.door(**{**panel, "cash_names": some})["no_toss_bars"] == "31"
    assert ept.door(**{**panel, "cash_names": set()})["no_toss_bars"] == f">={len(ept.SYMBOLS) - 7}"


def test_intraday_persistence_stays_inside_a_session():
    names = [f"N{k}" for k in range(8)]
    up = {n: k for k, n in enumerate(names)}
    down = {n: -k for k, n in enumerate(names)}
    points = [("2026-03-02", "10:00"), ("2026-03-02", "11:00"), ("2026-03-03", "10:00")]
    out = ept.intraday_persistence(points, [up, down, up], 1)
    assert (out["value"], out["counted"]) == (-1.0, 1)                  # 03-02 11:00 is not paired with 03-03


def test_intraday_persistence_keeps_the_names_floor_and_pairs_lag_points_ahead():
    """§337.3: the same names floor as the session lags — a pair with one name too few is not counted — and a
    lag of two pairs each point with the one two places later in the same session, never across the close."""
    names = [f"N{k}" for k in range(ept.DOOR_MIN_NAMES)]
    up = {n: k for k, n in enumerate(names)}
    down = {n: -k for k, n in enumerate(names)}
    thin = dict(list(up.items())[:-1])
    day = [("2026-03-02", f"{h}:00") for h in (10, 11, 12)]
    assert ept.intraday_persistence(day[:2], [up, thin], 1) == {"value": None, "counted": 0}
    assert ept.intraday_persistence(day[:2], [up, up], 1) == {"value": 1.0, "counted": 1}
    out = ept.intraday_persistence(day + [("2026-03-03", "10:00")], [up, up, down, up], 2)
    assert (out["value"], out["counted"]) == (-1.0, 1)      # 10:00 → 12:00 only; 11:00 → next day is dropped


def _thin_at_the_clock(panel, keep):
    """Five names at the 11:00 point of every session not in ``keep``: no new book is set there."""
    gaps = [dict(g) if clock != "11:00" or session in keep else dict(list(g.items())[:5])
            for (session, clock), g in zip(panel["points"], panel["gaps"])]
    return {**panel, "gaps": gaps}


def test_the_band_floor_counts_sessions_where_a_book_was_set():
    """90 sessions, a daily book: a book needs 20 cash returns from before its session, so 69 set one."""
    panel = _panel("daily")
    out = ept.door(**{**panel, "band_floor_sessions": 80})
    assert out["turnover"]["ratio"] == "UNCOUNTABLE" and out["turnover"]["settings"] == 69
    assert "STOP_DOOR_DAYS" in out["stops"] and "size" in out                # the other cells still show


def test_a_daily_floor_still_counts_settings_not_held_sessions():
    """§381 moved the weekly book's unit only: twenty daily sessions that set nothing still count short."""
    panel = _panel("daily")
    sessions = panel["sessions"]
    out = ept.door(**_thin_at_the_clock(panel, set(sessions[:50]) | set(sessions[70:])))
    assert out["period"] == "DAILY"
    assert out["turnover"]["settings"] < 60 <= out["turnover"]["held_sessions"]
    assert out["turnover"]["ratio"] == "UNCOUNTABLE" and "STOP_DOOR_DAYS" in out["stops"]


def test_a_weekly_book_set_twice_meets_the_held_floor():
    """The floor bounds the span held, not the settings: two settings early in the span pass 60, one does not
    (a single setting has no change for the band to read)."""
    panel = _panel("weekly", sessions_n=150)
    asked = [panel["points"][i][0] for i in ept.decision_points(panel["points"], "WEEKLY", clock="11:00", weekday=3)]
    first = asked[len(asked) - ept.door(**panel)["turnover"]["settings"]]
    others = set(panel["sessions"]) - set(asked)
    for n, stops in ((1, ["STOP_TURNOVER_BAND"]), (2, [])):
        keep = others | set(asked[asked.index(first):asked.index(first) + n])
        out = ept.door(**_thin_at_the_clock(panel, keep))
        assert out["turnover"]["settings"] == n and out["turnover"]["held_sessions"] >= 60
        assert out["stops"] == stops, (n, out["stops"])


# -- the return reading (a draft wired to no run) -------------------------------------------------------------

def _hour_end(day: str, hour: int) -> datetime.datetime:
    return datetime.datetime.fromisoformat(day).replace(hour=hour, tzinfo=datetime.timezone.utc)


def _row(i, held, scale=1.0, hedge=0.0, bridged=False, set_=True):
    return {"i": i, "book": held if set_ else None, "held": held, "exposure": -hedge, "bridged": bridged,
            "hedge": hedge, "sigma": None, "scale": scale, "set": set_}


def test_held_book_by_hand():
    """Bought at the next point's close (100), held as a quantity, funding on what it is worth, the second
    setting trims to half of the 1.0 the first set, which has grown to 1.21. The bar ending at 00:00 is the
    day before's."""
    h = [_hour_end("2026-03-02", 21), _hour_end("2026-03-02", 22), _hour_end("2026-03-02", 23), _hour_end("2026-03-03", 0),
         _hour_end("2026-03-03", 1)]
    rows = [_row(0, {"A": 1.0}), _row(2, {"A": 1.0}, scale=0.5)]
    out = ept.held_book(rows, offset=1, point_hours=h[:4], hours=h,
                        prices={"A": {h[1]: 100.0, h[2]: 110.0, h[3]: 121.0}},
                        trades_at={"A": dict.fromkeys(h, 1)}, funding={"A": {h[2]: 0.0001}},
                        funding_sign="long_pays_positive", bridge_name="SP", unit=0.001,
                        listed={"A": datetime.date(2026, 1, 1)}, session_days={"2026-03-02", "2026-03-03"}, events=[],
                        settlement="count_next_fill")
    day = out["daily"][datetime.date(2026, 3, 2)]
    assert day["gross"] == pytest.approx(0.21) and day["funding"] == pytest.approx(-0.00011)
    assert day["cost"] == pytest.approx(0.001 + 0.71 * 0.001)
    assert out["daily"][datetime.date(2026, 3, 3)] == {"gross": 0.0, "funding": 0.0, "cost": 0.0, "net": 0.0}
    assert out["counts"] == {"unfilled": 0, "carried_hours": 1, "funding_missing_hours": 2, "settled": 0,
                             "settled_at_perp_price": 0, "reentered": 0}
    assert out["first_day"] == datetime.date(2026, 3, 2) and out["bridge_from"] is None
    assert out["ages_raw"]["young"] == pytest.approx(day["net"])           # listed 60 days before
    assert out["ages"] == {"young": "FLOOR", "old": "FLOOR"}                # one name, two sessions
    assert out["turnover"] == pytest.approx((1.0 + 0.71) / 2 / 2)


def test_held_book_short_side_unfilled_names_and_funding_side():
    h = [_hour_end("2026-03-02", k) for k in (14, 15, 16)]
    base = dict(offset=1, point_hours=h, hours=h, bridge_name="SP", unit=0.0,
                listed={"S": datetime.date(2020, 1, 1), "T": datetime.date(2020, 1, 1)}, session_days=set(),
                events=[], settlement="count_next_fill")
    out = ept.held_book([_row(0, {"S": -1.0, "T": 1.0})], prices={"S": {h[1]: 50.0, h[2]: 100.0}, "T": {h[1]: 10.0}},
                        trades_at={"S": {h[1]: 3}, "T": {h[1]: 0}}, funding={"S": {h[2]: 0.01}},
                        funding_sign="long_pays_positive", **base)
    day = out["daily"][datetime.date(2026, 3, 2)]
    assert day["gross"] == pytest.approx(-1.0)                    # a short that doubles is twice as large
    assert day["funding"] == pytest.approx(0.02)                  # the long pays: the short of −2 receives 0.01 × 2
    assert out["counts"]["unfilled"] == 1                         # T's fill bar had no trade: never entered
    flipped = ept.held_book([_row(0, {"S": -1.0})], prices={"S": {h[1]: 50.0, h[2]: 100.0}},
                            trades_at={"S": {h[1]: 3}}, funding={"S": {h[2]: 0.01}},
                            funding_sign="short_pays_positive", **base)
    assert flipped["daily"][datetime.date(2026, 3, 2)]["funding"] == pytest.approx(-0.02)
    assert out["ages_raw"] == {"young": 0.0, "old": pytest.approx(day["net"])}
    with pytest.raises(ValueError, match="LISTING_DATE_MISSING"):
        ept.held_book([_row(0, {"S": -1.0})], prices={"S": {h[1]: 50.0}}, trades_at={"S": {h[1]: 1}}, funding={},
                      funding_sign="long_pays_positive", **{**base, "listed": {}})
    with pytest.raises(ValueError, match="FILL_HOUR_MISSING"):
        ept.held_book([_row(0, {"S": -1.0})], prices={}, trades_at={}, funding={},
                      funding_sign="long_pays_positive", **{**base, "hours": [h[0], h[2]]})
    with pytest.raises(ValueError):
        ept.held_book([], funding_sign="either", prices={}, trades_at={}, funding={}, **base)


def test_held_book_carries_the_bridge_with_the_book():
    h = [_hour_end("2026-03-18", k) for k in (14, 15, 16)]
    out = ept.held_book([_row(0, {"A": 1.0}, hedge=-0.4, bridged=True)], offset=1, point_hours=h, hours=h,
                        prices={"A": {h[1]: 10.0, h[2]: 11.0}, "SP": {h[1]: 100.0, h[2]: 101.0}},
                        trades_at={"A": {h[1]: 1}, "SP": {h[1]: 1}}, funding={}, funding_sign="long_pays_positive",
                        bridge_name="SP", unit=0.001, listed={"A": datetime.date(2025, 1, 1)}, session_days=set(),
                        events=[], settlement="count_next_fill")
    day = out["daily"][datetime.date(2026, 3, 18)]
    assert day["gross"] == pytest.approx(0.1 - 0.004) and day["cost"] == pytest.approx(1.4 * 0.001)
    assert out["bridge_from"] == datetime.date(2026, 3, 18)
    assert out["ages_raw"]["old"] == pytest.approx(0.1 - 0.001)                # the bridge in neither


def test_full_months_and_the_years_numbers_are_the_records():
    from scripts.research import basket_search, funding_basis
    assert ept.full_months(datetime.date(2026, 3, 15), datetime.date(2026, 6, 30)) == ["2026-04", "2026-05", "2026-06"]
    assert ept.full_months(datetime.date(2026, 3, 1), datetime.date(2026, 6, 29)) == ["2026-03", "2026-04", "2026-05"]
    assert ept.full_months(datetime.date(2026, 11, 2), datetime.date(2027, 1, 31)) == ["2026-12", "2027-01"]
    first, end = datetime.date(2026, 2, 10), datetime.date(2026, 9, 30)
    daily, day = {}, first
    while day <= end:
        daily[day] = {"net": ((day.toordinal() * 7919) % 23 - 10.5) / 1000}
        day += datetime.timedelta(days=1)
    series = ept.day_series(daily, first, end)
    months = ept.full_months(first, end)
    mine = ept.year_numbers(series, months)
    sharpe, values = basket_search.annual_sharpe(daily, first, end)
    assert len(values) == mine["months"] == 7 and mine["sharpe"] == sharpe
    assert mine["percent"] == pytest.approx(basket_search.total_position_annual_pct(round(sum(values) * 100, 2), 7),
                                            abs=0.011)
    assert ept.drawdown(series) == pytest.approx(funding_basis.max_drawdown(series))


def test_control_p_and_the_four_lines():
    assert ept.control_p(1.2, [1.5, None, 1.0, 1.2]) == pytest.approx(4 / 5)     # no Sharpe counts as above
    assert ept.control_p(None, [1.0]) is None
    good = {"sharpe": 1.0, "percent": 15.0, "drawdown": -0.2999}
    assert ept.clears(good, 0.049)
    assert not ept.clears({**good, "drawdown": -0.30}, 0.049)              # equal fails
    assert not ept.clears(good, 0.05) and not ept.clears({**good, "sharpe": None}, 0.01)
    assert not ept.clears({**good, "percent": 14.99}, 0.01)


def _reading(panel_kind: str = "daily", panel=None, **over):
    import random
    panel = panel or _panel(panel_kind)
    rng = random.Random("hours")
    door_out = ept.door(**panel)
    point_hours = [_hour_end(s, int(c[:2]) + 5) for s, c in panel["points"]]
    first = _hour_end(panel["sessions"][0], 1)
    span_end = datetime.date.fromisoformat(panel["sessions"][-1])
    last = _hour_end(panel["sessions"][-1], 0) + datetime.timedelta(days=1)
    hours = []
    while first <= last:
        hours.append(first)
        first += datetime.timedelta(hours=1)
    names = list(panel["closes"]) + ["SP"]
    prices, trades, funding = {}, {}, {}
    for n in names:
        price, prices[n], trades[n], funding[n] = 100.0, {}, {}, {}
        for h in hours:
            price *= 1 + rng.gauss(0, 0.004)
            prices[n][h] = price
            trades[n][h] = rng.choice((0, 2, 5, 9))
            funding[n][h] = rng.gauss(0.00001, 0.00002)
    listed = {n: datetime.date(2026, 1, 1) + datetime.timedelta(days=10 * k) for k, n in enumerate(panel["closes"])}
    args = dict(door_out=door_out, points=panel["points"], point_hours=point_hours, gaps=panel["gaps"],
                sessions=panel["sessions"], closes=panel["closes"], reference=panel["reference"],
                bridge=panel["bridge"], hours=hours, prices=prices, trades_at=trades, funding=funding,
                funding_sign="long_pays_positive", bridge_name="SP", listed=listed, middle_name="out",
                clock="11:00", weekday=None, sigma_missing="hold", seed="invented", span_end=span_end, controls=4,
                events=[], settlement="count_next_fill")
    return {**args, **over}


def test_the_reading_reads_only_behind_an_open_door():
    args = _reading()
    assert ept.read_returns(**{**args, "door_out": {**args["door_out"], "stops": ["STOP_GAP_LINE"]}}) == {
        "refused": ["STOP_GAP_LINE"]}
    assert ept.read_returns(**{**args, "door_out": {"stops": ["STOP_DOOR_DAYS"], "sessions": {}}}) == {
        "refused": ["STOP_DOOR_DAYS"]}
    with pytest.raises(ValueError, match="READ_PAST_SPAN_END"):
        ept.read_returns(**{**args, "span_end": args["span_end"] - datetime.timedelta(days=1)})


def test_the_reading_on_an_invented_panel_names_no_one():
    args = _reading()
    out = ept.read_returns(**args)
    assert set(out) == {"judgment", "controls", "delayed", "cost_double", "unsized", "parts_percent",
                        "monthly_percent", "bridge_before", "bridge_after", "listing_age_percent", "bridge_size",
                        "turnover_per_fill", "counts", "price_steps", "span"}
    j = out["judgment"]
    assert j["months"] == len(out["monthly_percent"]) >= 2 and j["sharpe"] is not None and j["clears"] in (True, False)
    assert j["p"] in {k / 5 for k in range(1, 6)}                       # (1 + k) ÷ (4 + 1)
    assert out["controls"]["books"] == 4
    assert out["cost_double"]["percent"] < j["percent"]                  # more cost, less net
    assert out["delayed"] != {k: j[k] for k in ("sharpe", "percent", "months", "drawdown")}
    parts = out["parts_percent"]
    assert parts["gross"] + parts["funding"] - parts["cost"] == pytest.approx(parts["net"])
    assert parts["net"] == pytest.approx(sum(out["monthly_percent"].values()))
    assert out["counts"]["unfilled"] > 0                                  # a quarter of the invented bars are empty
    text = json.dumps(out)
    assert not any(name in text for name in args["closes"]) and "SP" not in text
    assert ept.read_returns(**args) == out


def test_the_reading_holds_the_door_s_settings():
    """The reading sets the same books as the door: its unsized book trades and its sized book is at most as
    large; both come from one decision loop (``book_settings``)."""
    args = _reading()
    out = ept.read_returns(**args)
    assert out["unsized"]["months"] == out["judgment"]["months"]
    assert ept.door(**_panel("daily"))["size"]["share_below_one"] == 0.0     # τ never binds on this panel …
    assert out["unsized"]["percent"] == out["judgment"]["percent"]          # … so the two books are one


def test_the_listing_age_parts_add_up_to_the_whole_run_without_a_bridge():
    """Cell 11 covers every hour handed in, not only the complete months; without a bridge its parts are the
    whole run's net."""
    args = _reading()
    panel_bridge_off = {**args, "bridge": set()}
    out = ept.read_returns(**panel_bridge_off)
    window = ept.panel_window(args["sessions"], args["closes"], args["reference"])
    order = {s: k for k, s in enumerate(args["sessions"])}
    picks = ept.decision_points(args["points"], "DAILY", clock="11:00", weekday=None)
    rows = ept.book_settings(picks, lambda i: ept.side_weights(args["gaps"][i], window(order[args["points"][i][0]])[2],
                                                              window(order[args["points"][i][0]])[3], middle_name="out"),
                             window, lambda i: order[args["points"][i][0]], set(), sigma_missing="hold")
    book = ept.held_book(rows, offset=1, point_hours=args["point_hours"], hours=args["hours"], prices=args["prices"],
                         trades_at=args["trades_at"], funding=args["funding"], funding_sign="long_pays_positive",
                         bridge_name="SP", unit=ept.UNIT_COST, listed=args["listed"],
                         session_days=set(args["sessions"]), events=[], settlement="count_next_fill")
    whole = sum(d["net"] for d in book["daily"].values())
    assert book["ages_raw"]["young"] + book["ages_raw"]["old"] == pytest.approx(whole)
    assert out["listing_age_percent"] == book["ages"]


def test_held_book_does_not_look_ahead():
    """Moving every price, funding rate and trade count after an hour leaves every earlier day as it was."""
    args = _reading()
    cut = args["hours"][len(args["hours"]) // 2]
    window = ept.panel_window(args["sessions"], args["closes"], args["reference"])
    order = {s: k for k, s in enumerate(args["sessions"])}
    picks = ept.decision_points(args["points"], "DAILY", clock="11:00", weekday=None)
    at = lambda i: ept.side_weights(args["gaps"][i], *window(order[args["points"][i][0]])[2:], middle_name="out")  # noqa: E731
    rows = ept.book_settings(picks, at, window, lambda i: order[args["points"][i][0]], args["bridge"], sigma_missing="hold")
    run = lambda prices, funding, trades: ept.held_book(  # noqa: E731
        rows, offset=1, point_hours=args["point_hours"], hours=args["hours"], prices=prices, trades_at=trades,
        funding=funding, funding_sign="long_pays_positive", bridge_name="SP", unit=ept.UNIT_COST,
        listed=args["listed"], session_days=set(args["sessions"]), events=[], settlement="count_next_fill")
    before = run(args["prices"], args["funding"], args["trades_at"])
    late = lambda table, f: {n: {h: (f(v) if h > cut else v) for h, v in row.items()} for n, row in table.items()}  # noqa: E731
    after = run(late(args["prices"], lambda v: v * 1.5), late(args["funding"], lambda v: -v),
                late(args["trades_at"], lambda v: 0))
    early = [d for d in before["daily"] if d < ept.utc_day(cut)]
    assert early and all(before["daily"][d] == after["daily"][d] for d in early)
    assert before["daily"] != after["daily"]


def test_bridge_months_split_around_the_first_bridged_fill():
    months = ["2026-02", "2026-03", "2026-04", "2026-05"]
    assert ept.bridge_months(months, datetime.date(2026, 3, 18)) == (["2026-02"], ["2026-04", "2026-05"])
    assert ept.bridge_months(months, datetime.date(2026, 4, 1)) == (["2026-02", "2026-03"], ["2026-04", "2026-05"])
    assert ept.bridge_months(months, None) == (months, [])


def test_the_reading_with_a_size_rule_that_bites():
    """Cash days at 6%: σ_t passes τ, the scale drops below one, and the book without the size rule differs."""
    panel = _panel("daily", cash_vol=0.06)
    door_out = ept.door(**panel)
    assert door_out["stops"] == [] and door_out["size"]["share_below_one"] > 0.5
    args = _reading(panel=panel)
    out = ept.read_returns(**args)
    assert out["unsized"] != {k: out["judgment"][k] for k in ("sharpe", "percent", "months", "drawdown")}
    assert out["bridge_size"]["with"]["settings"] > 0


def test_the_reading_on_a_weekly_door():
    """The band's floor of 60, counted in held sessions (§381), lets a weekly book through to the reading."""
    panel = _panel("weekly", sessions_n=150)
    assert panel["band_floor_sessions"] == 60
    door_out = ept.door(**panel)
    assert door_out["period"] == "WEEKLY" and door_out["stops"] == []
    out = ept.read_returns(**_reading(panel=panel, weekday=3))
    assert out["judgment"]["months"] >= 2 and out["controls"]["books"] == 4


def test_a_point_that_sets_no_book_trades_nothing():
    """Under eight usable names nothing new is set: the held quantity rides on, no trade, no cost (§339.1)."""
    h = [_hour_end("2026-03-02", k) for k in (14, 15, 16, 17)]
    args = dict(offset=1, point_hours=h, hours=h, prices={"A": {h[1]: 100.0, h[2]: 110.0, h[3]: 121.0}},
                trades_at={"A": dict.fromkeys(h, 1)}, funding={}, funding_sign="long_pays_positive",
                bridge_name="SP", unit=0.001, listed={"A": datetime.date(2020, 1, 1)}, session_days=set(),
                events=[], settlement="count_next_fill")
    out = ept.held_book([_row(0, {"A": 1.0}), _row(2, {"A": 1.0}, scale=0.5, set_=False)], **args)
    assert out["daily"][datetime.date(2026, 3, 2)]["cost"] == pytest.approx(0.001)    # the first buy only
    assert out["daily"][datetime.date(2026, 3, 2)]["gross"] == pytest.approx(0.21)


def test_the_scale_moves_only_where_a_book_is_set():
    window = lambda k: ({"a": {}, "b": {}}, {}, {}, {"a": 1.0, "b": 1.0})  # noqa: E731
    books = {0: {"a": 0.5, "b": -0.5}, 1: None, 2: {"a": 0.5, "b": -0.5}}
    rows = ept.book_settings([0, 1, 2], books.get, window, lambda i: 0, set(), sigma_missing="one")
    assert [r["set"] for r in rows] == [True, False, True]
    assert rows[1]["scale"] == rows[0]["scale"] and rows[1]["sigma"] == rows[0]["sigma"]


# -- splits and reverse splits (loop §386; a draft wired to no run) --------------------------------------------

def _split_hours():
    return [_hour_end("2026-11-19", k) for k in (19, 20, 21, 22)] + [_hour_end("2026-11-20", k) for k in (14, 15)]


def _split_book(settlement, *, price=None, side=1.0, ratio=8.0, events=True, second_fill=True):
    """One name bought at 20:00 (800), the venue settles it at 21:00 (still 800 on the old basis), the market
    reopens at the split-adjusted price (100 at 22:00 and next morning, then 110 at 15:00), and a second fill at
    14:00 sets the same target. ``ratio`` 0.125 with prices ×64 is a 1-for-8 reverse split of the same move."""
    h = _split_hours()
    old, new = (800.0, 100.0) if ratio > 1 else (10.0, 80.0)
    rows = [_row(0, {"A": side})] + ([_row(3, {"A": side})] if second_fill else [])
    return ept.held_book(rows, offset=1, point_hours=h, hours=h,
                         prices={"A": {h[1]: old, h[2]: old, h[3]: new, h[4]: new, h[5]: new * 1.1}},
                         trades_at={"A": dict.fromkeys(h, 1)}, funding={}, funding_sign="long_pays_positive",
                         bridge_name="SP", unit=0.001, listed={"A": datetime.date(2020, 1, 1)}, session_days=set(),
                         events=[{"name": "A", "hour": h[2], "ratio": ratio, "price": price}] if events else [],
                         settlement=settlement)


def _total(out, part):
    return sum(d[part] for d in out["daily"].values())


def test_an_unlisted_split_is_a_loss_the_book_never_took():
    """The draft before §386: an 8-for-1 split read as a price move takes 87.5% off a long and adds it to a
    short (here with the morning's 10% on top). This is what ``price_steps`` stops before any book runs."""
    assert _total(_split_book("count_next_fill", events=False, second_fill=False), "gross") == pytest.approx(
        110 / 800 - 1)
    assert _total(_split_book("count_next_fill", events=False, second_fill=False, side=-1.0),
                  "gross") == pytest.approx(1 - 110 / 800)


@pytest.mark.parametrize("side", [1.0, -1.0])
def test_counting_the_settlement_closes_the_position_and_buys_back_at_the_next_fill(side):
    out = _split_book("count_next_fill", side=side)
    assert _total(out, "gross") == pytest.approx(0.1 * side)        # only the move after the buy-back at 14:00
    assert _total(out, "cost") == pytest.approx(2 * 0.001)          # settling costs nothing, buying back is a trade
    assert out["counts"]["settled"] == 1 and out["counts"]["settled_at_perp_price"] == 1
    assert out["counts"]["reentered"] == 0


def test_the_settle_price_is_marked_before_the_position_closes():
    """The documented price is the cash close; 820 against the perp's 800 adds the 2.5% the stand-in misses."""
    out = _split_book("count_next_fill", price=820.0, second_fill=False)
    assert _total(out, "gross") == pytest.approx(0.025)
    assert out["counts"]["settled_at_perp_price"] == 0


def test_counting_the_settlement_buys_back_at_the_first_bar_with_a_trade():
    """§386.3 가2: the last target is bought back at 22:00, the first hour after the settlement with a trade,
    so the morning's 10% counts; the 14:00 fill finds the target already held and trades nothing."""
    out = _split_book("count_first_bar")
    assert _total(out, "gross") == pytest.approx(0.1)
    assert out["counts"]["reentered"] == 1
    assert _total(out, "cost") == pytest.approx(0.001 + 0.001)          # the first buy and the buy-back
    nofill = _split_book("count_first_bar", second_fill=False)
    assert _total(nofill, "gross") == pytest.approx(0.1) and nofill["counts"]["reentered"] == 1


@pytest.mark.parametrize("ratio", [8.0, 0.125])
def test_splicing_holds_through_at_no_cost(ratio):
    out = _split_book("splice", ratio=ratio, second_fill=False)
    assert _total(out, "gross") == pytest.approx(0.1) and _total(out, "cost") == pytest.approx(0.001)
    assert out["counts"]["settled"] == 1


def test_a_reverse_split_counted_settles_at_zero_and_does_not_book_seven_times():
    unlisted = _split_book("count_next_fill", ratio=0.125, events=False, second_fill=False)
    assert _total(unlisted, "gross") == pytest.approx(88 / 10 - 1)
    out = _split_book("count_next_fill", ratio=0.125, second_fill=False)
    assert _total(out, "gross") == pytest.approx(0.0) and not out["counts"]["reentered"]


def test_nothing_is_bought_back_in_the_settle_hour():
    """A fill that falls in the settle hour cannot buy at the old basis: the name is left unfilled there."""
    h = _split_hours()
    out = ept.held_book([_row(0, {"A": 1.0}), _row(1, {"A": 1.0}, scale=0.5)], offset=1, point_hours=h,
                        hours=h, prices={"A": {h[1]: 800.0, h[2]: 800.0, h[3]: 100.0}},
                        trades_at={"A": dict.fromkeys(h, 1)}, funding={}, funding_sign="long_pays_positive",
                        bridge_name="SP", unit=0.001, listed={"A": datetime.date(2020, 1, 1)}, session_days=set(),
                        events=[{"name": "A", "hour": h[2], "ratio": 8.0, "price": None}],
                        settlement="count_next_fill")
    assert _total(out, "gross") == pytest.approx(0.0) and out["counts"]["unfilled"] == 1


@pytest.mark.parametrize("settlement", ["count_next_fill", "count_first_bar"])
def test_a_name_not_held_is_not_bought_in_the_settle_hour(settlement):
    """The settlement is at the cash close, the last in-session point, so a fill can land there on a name not
    yet held; buying it at the old basis would book the step."""
    h = _split_hours()
    out = ept.held_book([_row(1, {"A": 1.0})], offset=1, point_hours=h, hours=h,
                        prices={"A": {h[2]: 800.0, h[3]: 100.0}}, trades_at={"A": dict.fromkeys(h, 1)}, funding={},
                        funding_sign="long_pays_positive", bridge_name="SP", unit=0.001,
                        listed={"A": datetime.date(2020, 1, 1)}, session_days=set(),
                        events=[{"name": "A", "hour": h[2], "ratio": 8.0, "price": None}], settlement=settlement)
    assert _total(out, "gross") == 0.0 and out["counts"]["unfilled"] == 1 and out["counts"]["settled"] == 0


def test_a_bad_event_or_settlement_stops():
    h = _split_hours()
    base = dict(offset=1, point_hours=[h[0]], hours=h, prices={}, trades_at={}, funding={},
                funding_sign="long_pays_positive", bridge_name="SP", unit=0.0, listed={}, session_days=set())
    with pytest.raises(ValueError, match="settlement must be"):
        ept.held_book([], events=[], settlement="drop_the_name", **base)
    with pytest.raises(ValueError, match="EVENT_HOUR_MISSING"):
        ept.held_book([], events=[{"name": "A", "hour": h[0] - datetime.timedelta(hours=5), "ratio": 8.0,
                                   "price": None}], settlement="splice", **base)
    with pytest.raises(ValueError, match="EVENT_RATIO_NOT_POSITIVE"):
        ept.held_book([], events=[{"name": "A", "hour": h[2], "ratio": 0.0, "price": None}], settlement="splice",
                      **base)


def _steps_panel(perp_after: float, cash_after: float):
    """Two 2026 sessions: the perp's last in-session bar and the cash adjusted close, 100 on the first."""
    s1, s2 = "2026-11-18", "2026-11-19"
    h1, h2 = ept.hour_ends(s1)[-1], ept.hour_ends(s2)[-1]
    return dict(prices={"A": {h1: 100.0, h2: perp_after}, "SP": {h1: 50.0, h2: 51.0}},
                closes={"A": {s1: 100.0, s2: cash_after}}, sessions=[s1, s2]), h1


@pytest.mark.parametrize("perp, cash", [(60.0, 60.0), (100.0, 102.0), (125.0, 100.0)])
def test_a_move_on_both_sides_or_inside_the_bound_passes(perp, cash):
    args, _ = _steps_panel(perp, cash)
    assert ept.price_steps(events=[], **args) == {"pairs": 1, "names_unchecked": 1, "events_met": 0,
                                                  "events_checked": 0}


@pytest.mark.parametrize("ratio", [8.0, 1.5, 0.125, 2.0])
def test_an_unlisted_step_on_the_perp_alone_stops(ratio):
    """8-for-1, 3-for-2, 1-for-8 and 2-for-1: each moves the perp alone by log(ratio), past 0.3."""
    args, _ = _steps_panel(100.0 / ratio, 100.0)
    with pytest.raises(ValueError, match="UNLISTED_PRICE_STEP"):
        ept.price_steps(events=[], **args)


def test_a_listed_event_explains_the_step_and_a_wrong_ratio_stops():
    args, settle = _steps_panel(12.5, 100.0)
    event = {"name": "A", "hour": settle, "ratio": 8.0, "price": None}
    assert ept.price_steps(events=[event], **args)["events_met"] == 1
    with pytest.raises(ValueError, match="EVENT_HOUR_MISMATCH"):
        ept.price_steps(events=[{**event, "ratio": 2.0}], **args)


def test_unadjusted_cash_closes_hide_an_unlisted_split_and_flag_a_listed_one():
    """What the guard cannot see (§387): when the cash side steps too, an unlisted split passes, and a listed
    one shows as a mismatch, the one sign that the closes came back unadjusted."""
    args, settle = _steps_panel(12.5, 12.5)
    assert ept.price_steps(events=[], **args)["pairs"] == 1
    with pytest.raises(ValueError, match="LISTED_EVENT_STEP_MISMATCH"):
        ept.price_steps(events=[{"name": "A", "hour": settle, "ratio": 8.0, "price": None}], **args)


def test_the_reading_stops_on_a_step_planted_in_one_name():
    args = _reading()
    name, cut = sorted(args["closes"])[3], args["hours"][len(args["hours"]) // 2]
    planted = {**args["prices"], name: {h: (v / 8 if h > cut else v) for h, v in args["prices"][name].items()}}
    with pytest.raises(ValueError, match="UNLISTED_PRICE_STEP"):
        ept.read_returns(**{**args, "prices": planted})
    out = ept.read_returns(**args)
    assert out["price_steps"]["pairs"] > 0 and out["price_steps"]["names_unchecked"] == 0      # the bridge too


def test_a_spliced_listed_split_leaves_every_book_as_it_was():
    """The events reach every book the reading runs, the 4 controls, the delayed and doubled-cost books
    included: a ÷8 step planted in one name and listed with "splice" gives the reading of the unplanted panel."""
    args = _reading()
    cut = args["hours"][len(args["hours"]) // 2]
    plain = ept.read_returns(**{**args, "settlement": "splice"})
    for name in sorted(args["closes"]):
        planted = {**args["prices"], name: {h: (v / 8 if h > cut else v) for h, v in args["prices"][name].items()}}
        out = ept.read_returns(**{**args, "prices": planted, "settlement": "splice",
                                  "events": [{"name": name, "hour": cut, "ratio": 8.0, "price": None}]})
        if out["counts"]["settled"]:
            break
    assert out["counts"]["settled"] == 1 and out["price_steps"]["events_checked"] == 1
    for key in set(plain) - {"counts", "price_steps"}:
        assert _close(out[key], plain[key]), key


def _close(a, b):
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_close(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(_close(x, y) for x, y in zip(a, b))
    if isinstance(a, float) and isinstance(b, float):
        return a == pytest.approx(b, rel=1e-9, abs=1e-12)
    return a == b


@pytest.mark.parametrize("shift", [-1, 1])
def test_an_event_listed_an_hour_off_stops(shift):
    """Listed an hour early or late, the session pair still holds the event, so only the perp-alone check sees
    it; without that check the counting ways book the step and "splice" books it twice."""
    h = _split_hours()
    prices = {"A": {h[1]: 800.0, h[2]: 800.0, h[3]: 100.0, h[4]: 100.0}}
    event = {"name": "A", "hour": h[2] + datetime.timedelta(hours=shift), "ratio": 8.0, "price": None}
    with pytest.raises(ValueError, match="EVENT_HOUR_MISMATCH"):
        ept.price_steps(prices=prices, closes={}, sessions=[], events=[event])
    assert ept.price_steps(prices=prices, closes={}, sessions=[], events=[{**event, "hour": h[2]}])[
        "events_checked"] == 1
    with pytest.raises(ValueError, match="EVENT_PRICES_MISSING"):
        ept.price_steps(prices=prices, closes={}, sessions=[], events=[{**event, "hour": h[4]}])
    with pytest.raises(ValueError, match="EVENT_RATIO_NOT_POSITIVE"):
        ept.price_steps(prices=prices, closes={}, sessions=[], events=[{**event, "hour": h[2], "ratio": 0.0}])


def test_a_cell_shows_its_value_only_at_both_floors():
    """§357.4: a cell under the name floor or the session floor says FLOOR, whatever the value; at both floors
    the value passes through unchanged, a None included."""
    n, s = ept.CELL_MIN_NAMES, ept.CELL_MIN_SESSIONS
    assert ept.floored(0.25, n, s) == 0.25
    assert ept.floored(None, n, s) is None
    assert ept.floored(0.25, n - 1, s) == "FLOOR"
    assert ept.floored(0.25, n, s - 1) == "FLOOR"
    assert ept.floored([1.0, 2.0], 0, 0) == "FLOOR"


def test_quartiles_need_two_values_and_use_the_inclusive_method():
    """Pins the draft's current form, not a registered line: no section of the loop record fixes the quantile
    method, so a door PR that changes it changes this test with it."""
    assert ept.quartiles([]) is None
    assert ept.quartiles([3.0]) is None
    assert ept.quartiles([1.0, 2.0, 3.0, 4.0, 5.0]) == [2.0, 3.0, 4.0]
    assert ept.quartiles([5.0, 1.0]) == [2.0, 3.0, 4.0]


def test_judged_reads_complete_months_but_draws_down_from_the_first_day():
    """§352.4 · §353.1 (the numbers in the code's docstrings): the Sharpe and the percent are on complete months only, so a loss in the book's partial
    first month leaves them alone; the drawdown runs from the first day and keeps it. A day's amount is halved
    (the total of 2), and a day the book did not stand counts 0."""
    d = datetime.date
    daily = {d(2026, 1, 20): {"net": -0.2}, d(2026, 2, 10): {"net": 0.04},
             d(2026, 3, 10): {"net": 0.02}, d(2026, 4, 10): {"net": 0.06}}
    out = ept.judged(daily, d(2026, 1, 15), d(2026, 4, 30))
    assert out["months"] == 3
    assert out["sharpe"] == round(0.02 / 0.01 * math.sqrt(12), 3)
    assert out["percent"] == 24.0
    assert out["drawdown"] == pytest.approx(-0.1)
    without_the_loss = ept.judged({k: v for k, v in daily.items() if k.month != 1}, d(2026, 1, 15), d(2026, 4, 30))
    assert (without_the_loss["sharpe"], without_the_loss["percent"]) == (out["sharpe"], out["percent"])
    assert without_the_loss["drawdown"] == 0.0
    cut = ept.judged(daily, d(2026, 1, 15), d(2026, 4, 29))
    assert cut["months"] == 2 and cut["percent"] == pytest.approx(0.03 * 100 / (2 / 12), abs=0.01)


def test_the_midnight_hour_is_the_day_befores_and_the_year_numbers_keep_empty_months():
    """`utc_day` puts the bar ending at 00:00 on the day before (§352.4, as the code's docstring numbers it).
    `year_numbers` counts a complete month with no day as 0 and gives no Sharpe from one month or a flat line, as the
    record's `basket_search.annual_sharpe` does. Through `judged` a month with no day cannot occur (`day_series`
    fills every day); the direct call is what is pinned here."""
    from scripts.research import basket_search
    utc = datetime.timezone.utc
    assert ept.utc_day(datetime.datetime(2026, 3, 3, 0, 0, tzinfo=utc)) == datetime.date(2026, 3, 2)
    assert ept.utc_day(datetime.datetime(2026, 3, 3, 1, 0, tzinfo=utc)) == datetime.date(2026, 3, 3)
    assert ept.utc_day(datetime.datetime(2026, 1, 1, 0, 0, tzinfo=utc)) == datetime.date(2025, 12, 31)
    d = datetime.date
    gap = ept.year_numbers({d(2026, 4, 10): 0.03, d(2026, 6, 10): 0.03}, ["2026-04", "2026-05", "2026-06"])
    assert gap["monthly"] == [0.03, 0.0, 0.03] and gap["months"] == 3
    assert gap["sharpe"] == round(0.02 / statistics.stdev([0.03, 0.0, 0.03]) * math.sqrt(12), 3)
    assert gap["percent"] == pytest.approx(0.06 * 100 / (3 / 12))
    one = ept.year_numbers({d(2026, 4, 10): 0.03, d(2026, 3, 31): 0.5}, ["2026-04"])
    assert (one["sharpe"], one["monthly"]) == (None, [0.03])                 # a day outside the months is not read
    flat = ept.year_numbers({d(2026, 4, 1): 0.01, d(2026, 5, 1): 0.01}, ["2026-04", "2026-05"])
    assert flat["sharpe"] is None and flat["percent"] == pytest.approx(12.0)
    assert ept.year_numbers({}, [])["percent"] is None
    for series, start, end, mine in ((
            {d(2026, 4, 10): 0.03, d(2026, 6, 10): 0.03}, d(2026, 4, 1), d(2026, 6, 30), gap), (
            {d(2026, 4, 10): 0.03, d(2026, 3, 31): 0.5}, d(2026, 4, 1), d(2026, 4, 30), one), (
            {d(2026, 4, 1): 0.01, d(2026, 5, 1): 0.01}, d(2026, 4, 1), d(2026, 5, 31), flat)):
        record = basket_search.annual_sharpe({k: {"net": v} for k, v in series.items()}, start, end)
        assert record == (mine["sharpe"], mine["monthly"])


def test_the_bundle_takes_dot_slash_names_stops_on_a_root_entry_and_on_an_oversized_member(monkeypatch):
    """A ``./``-prefixed member is the expected file. A root ``.`` entry, which ``tar -C <dir> -cf - .`` writes
    first, stops as an unexpected member: this pins the draft's current form, not a registered line (the bundle's
    form is left to the registration, §375.2). A member over the size cap stops even when its hash matches."""
    dotted = {f"./{ept.funding_file(s)}": b for s, b in FUND.items()}
    assert ept.read_funding_bundle(_bundle(dotted), FUND_HASH) == FUND
    with pytest.raises(ept.Stopped) as stop:
        ept.read_funding_bundle(_bundle(dotted, directory="."), FUND_HASH)
    assert (stop.value.name, stop.value.detail) == ("BUNDLE_UNEXPECTED_MEMBER", ".")
    monkeypatch.setattr(ept, "FUNDING_FILE_MAX_BYTES", max(len(b) for b in FUND.values()) - 1)
    with pytest.raises(ept.Stopped) as stop:
        ept.read_funding_bundle(_bundle({ept.funding_file(s): b for s, b in FUND.items()}), FUND_HASH)
    assert stop.value.name == "BUNDLE_MEMBER_TOO_LARGE"


def test_a_name_leaves_the_book_whole_when_a_later_fill_drops_it():
    """A fill whose target leaves a held name out sells all of it at that fill's price, and nothing after it is
    the book's (`held_book`, §352.4)."""
    h = [_hour_end("2026-03-02", k) for k in (14, 15, 16, 17)]
    base = dict(offset=1, point_hours=h, hours=h, bridge_name="SP", unit=0.0, listed={"S": datetime.date(2020, 1, 1)},
                session_days=set(), events=[], settlement="count_next_fill", funding={}, funding_sign="long_pays_positive",
                prices={"S": {h[1]: 100.0, h[2]: 110.0, h[3]: 121.0}}, trades_at={"S": {h[1]: 1, h[2]: 1, h[3]: 1}})
    kept = ept.held_book([_row(0, {"S": 1.0})], **base)
    left = ept.held_book([_row(0, {"S": 1.0}), _row(1, {})], **base)
    day = datetime.date(2026, 3, 2)
    assert kept["daily"][day]["gross"] == pytest.approx(0.21)               # 100 → 121 held through
    assert left["daily"][day]["gross"] == pytest.approx(0.10)               # sold at 110; the step to 121 is not its
    priced = ept.held_book([_row(0, {"S": 1.0}), _row(1, {})], **{**base, "unit": 0.001})
    assert priced["daily"][day]["cost"] == pytest.approx(0.001 + 0.0011)    # in at 1, out at what it grew to (1.1)


def test_the_door_stops_on_the_gap_line_and_a_flat_pair_is_not_counted():
    """Gaps shrunk by one factor keep every rank, so the period rule reads as before, and the spread falls under
    the line: the door stops on its gap line (§350.4). A pair whose gaps are all equal has no rank correlation and
    is counted as flat, not as a value (§337.3)."""
    panel = _panel("daily")
    shrunk = {**panel, "gaps": [{n: v * 0.05 for n, v in g.items()} for g in panel["gaps"]]}
    before, out = ept.door(**panel), ept.door(**shrunk)
    assert before["stops"] == [] and out["period"] == before["period"] == "DAILY"
    assert out["stops"] == ["STOP_GAP_LINE"] and out["gap_line"]["stop"] is True
    names = [f"N{k}" for k in range(ept.DOOR_MIN_NAMES)]
    even = dict.fromkeys(names, 0.001)
    ranked = {n: k / 1000 for k, n in enumerate(names)}
    points = [("2026-03-02", "11:00"), ("2026-03-03", "11:00"), ("2026-03-04", "11:00")]
    out = ept.persistence(points, [even, even, ranked], ["2026-03-02", "2026-03-03", "2026-03-04"], 1)
    assert (out["flat"], out["counted"], out["value"]) == (2, 0, None)


def test_the_reading_refuses_when_no_book_was_ever_set():
    """Gaps with fewer names than the door's floor never set a book, so there is no fill, no first day and nothing
    to judge. (A set book whose fills find no trade still has a first day: the reading starts at the fill hour.)"""
    args = _reading()
    thin = [dict(list(g.items())[:ept.DOOR_MIN_NAMES - 1]) for g in args["gaps"]]
    assert ept.read_returns(**{**args, "gaps": thin}) == {"refused": ["NO_BOOK"]}


def _settled_book(second=None, trades=(1, 1, 1, 0, 1, 1), absent=()):
    """A, bought at 13:00 at 800 and settled 8-for-1 at 14:00, "count_first_bar"; ``second`` is a target whose
    fill is the settle hour itself. ``trades`` are A's trades at 12:00-17:00, ``absent`` the hours with no bar."""
    h = [_hour_end("2026-03-02", k) for k in range(12, 18)]
    prices = dict(zip(h, (800.0, 800.0, 800.0, 100.0, 110.0, 121.0)))
    return ept.held_book([_row(0, {"A": 1.0})] + ([_row(1, second)] if second is not None else []),
                         offset=1, point_hours=h, hours=h,
                         prices={"A": {k: v for k, v in prices.items() if k not in [h[i] for i in absent]}},
                         trades_at={"A": dict(zip(h, trades))}, funding={}, funding_sign="long_pays_positive",
                         bridge_name="SP", unit=0.001, listed={"A": datetime.date(2020, 1, 1)}, session_days=set(),
                         events=[{"name": "A", "hour": h[2], "ratio": 8.0, "price": None}],
                         settlement="count_first_bar")


def test_the_buy_back_waits_for_a_bar_with_a_trade_and_skips_a_name_the_fill_dropped():
    """§386.3 가2: an hour with no trade, or with no bar, is passed over and the next one with a trade is the
    buy-back. A name the settle hour's own fill leaves out is not bought back."""
    first = _settled_book(trades=(1, 1, 1, 1, 1, 1))
    assert _total(first, "gross") == pytest.approx(0.21) and first["counts"]["reentered"] == 1      # bought at 100
    for waited in (_settled_book(), _settled_book(trades=(1,) * 6, absent=(3,))):
        assert _total(waited, "gross") == pytest.approx(0.1) and waited["counts"]["reentered"] == 1  # bought at 110
        assert _total(waited, "cost") == pytest.approx(0.002)
    dropped = _settled_book(second={}, trades=(1,) * 6)
    assert (dropped["counts"]["settled"], dropped["counts"]["reentered"]) == (1, 0)
    assert _total(dropped, "gross") == pytest.approx(0.0) and _total(dropped, "cost") == pytest.approx(0.001)


def test_a_name_whose_closes_make_no_pair_is_counted_as_unchecked():
    sessions = ["2026-03-02", "2026-03-03"]
    ends = [ept.hour_ends(s)[-1] for s in sessions]
    both = {ends[0]: 100.0, ends[1]: 101.0}
    out = ept.price_steps(prices={"PAIRED": both, "ONE_CLOSE": both, "NO_CLOSE": both},
                          closes={"PAIRED": dict(zip(sessions, (50.0, 50.5))), "ONE_CLOSE": {sessions[0]: 50.0}},
                          sessions=sessions, events=[])
    assert (out["pairs"], out["names_unchecked"]) == (1, 2)
    assert ept.capped({}, 0.4) == {}


# -- the equal side of the lines the record fixed: which way a value standing exactly on a line falls ---------
def test_the_period_rule_on_its_lines():
    """§337.3: step 1 is ``p1 < 0.5``; steps 2 and 3 are ``≥ 0.5``."""
    half = ept.PERSISTENCE_LINE
    assert ept.period_rule(half, 0.0, 0.0) == "DAILY"                                    # 0.5 itself is not below
    assert ept.period_rule(math.nextafter(half, 0), 0.0, 0.0) == "STOP_P1"
    assert ept.period_rule(half, half, half * half) == "STOP_STANDING"
    assert ept.period_rule(half, half * half, 0.0) == "WEEKLY"


def test_eight_names_set_a_book_and_no_spread_leaves_the_scale_at_one():
    names = [f"N{k}" for k in range(ept.DOOR_MIN_NAMES)]                                 # §339.1: eight or more
    gaps, flat = {n: k / 1000 for k, n in enumerate(names)}, dict.fromkeys(names, 0.02)
    assert len(ept.side_weights(gaps, flat, dict.fromkeys(names, 1.0), middle_name="out")) == len(names)
    assert ept.side_weights({n: gaps[n] for n in names[1:]}, flat, dict.fromkeys(names, 1.0), middle_name="out") is None
    assert ept.scale(0.0, 0.3, sigma_missing="hold") == 1.0


def test_a_spread_equal_to_the_gap_line_is_not_over_it_and_fifteen_sessions_fill_a_month(monkeypatch):
    """§350.4 counts the points whose spread goes over the line; §357.4 shows a cell from fifteen sessions."""
    names = [f"N{k}" for k in range(ept.DOOR_MIN_NAMES)]
    gaps = {n: k / 1000 for k, n in enumerate(names)}
    book = {n: (-0.25 if k >= 4 else 0.25) for k, n in enumerate(names)}
    points = [(f"2026-03-{d:02d}", c) for d in range(1, ept.CELL_MIN_SESSIONS + 1) for c in ("10:00", "11:00")]
    spread = ept.gap_spread(book, gaps)
    monkeypatch.setattr(ept, "GAP_LINE", spread)
    on = ept.gap_line(points, [gaps] * len(points), lambda i: book)
    assert (on["share"], on["share_on_own_point"], on["by_month"]) == (0.0, 0.0, {"2026-03": 0.0})
    assert ept.gap_line(points[2:], [gaps] * (len(points) - 2), lambda i: book)["by_month"] == {"2026-03": "FLOOR"}
    monkeypatch.setattr(ept, "GAP_LINE", math.nextafter(spread, 0))
    over = ept.gap_line(points, [gaps] * len(points), lambda i: book)
    assert (over["share"], over["share_on_own_point"], over["by_month"]) == (1.0, 1.0, {"2026-03": 1.0})


def test_the_door_reads_from_sixty_sessions_and_the_band_includes_its_ends(monkeypatch):
    """§357.4: sixty sessions or more, counted line by line. The gap line is the short one: a book needs twenty cash
    returns first, so it stands on 21 sessions fewer than the panel has and the door reads from 81. The turnover
    band stops outside 0.8-1.25 (§354.4), so a ratio on an end passes."""
    assert ept.door(**_panel("daily", sessions_n=80)) == {
        "stops": ["STOP_DOOR_DAYS"], "sessions": {"p1": 79, "p5": 75, "p20": 60, "gap_line": 59}}
    out = ept.door(**_panel("daily", sessions_n=81))
    assert out["gap_line"]["sessions"] == 60 and out["stops"] == []
    panel = _panel("daily")
    base = ept.door(**panel)["turnover"]
    assert ept.door(**{**panel, "band_floor_sessions": base["settings"]})["turnover"] == base
    monkeypatch.setattr(ept, "TURNOVER_BAND", (base["ratio"], base["ratio"]))
    assert ept.door(**panel)["stops"] == []
    for n, shown in ((ept.CELL_MIN_NAMES, True), (ept.CELL_MIN_NAMES - 1, False)):
        few = [{s: row[s] for s in sorted(row)[:n]} for row in panel["premium"]]
        assert (ept.door(**{**panel, "premium": few})["premium"] != "FLOOR") is shown


def test_an_event_on_a_session_end_belongs_to_the_next_pair_only():
    """The settle hour's price is still on the old basis (§386.4), so an event at the hour that closes one pair
    and opens the next is met once, in the next."""
    sessions = ["2026-03-02", "2026-03-03", "2026-03-04"]
    ends = [ept.hour_ends(s)[-1] for s in sessions]
    out = ept.price_steps(prices={"A": dict(zip(ends, (800.0, 800.0, 100.0)))},
                          closes={"A": dict.fromkeys(sessions, 100.0)}, sessions=sessions,
                          events=[{"name": "A", "hour": ends[1], "ratio": 8.0, "price": None}])
    assert (out["pairs"], out["events_met"]) == (2, 1)


def test_the_ninetieth_day_after_listing_is_old():
    """The record says "within 90 days" (§335.1) and not which side day 90 falls on: this pins the draft's form."""
    h = [_hour_end("2026-03-02", k) for k in (14, 15, 16)]
    for age, bucket in ((ept.LISTING_AGE_DAYS - 1, "young"), (ept.LISTING_AGE_DAYS, "old")):
        out = ept.held_book([_row(0, {"A": 1.0})], offset=1, point_hours=h, hours=h,
                            prices={"A": {h[1]: 100.0, h[2]: 110.0}}, trades_at={"A": {h[1]: 1}}, funding={},
                            funding_sign="long_pays_positive", bridge_name="SP", unit=0.0,
                            listed={"A": datetime.date(2026, 3, 2) - datetime.timedelta(days=age)},
                            session_days=set(), events=[], settlement="count_next_fill")
        assert out["ages_raw"][bucket] == pytest.approx(0.1)
