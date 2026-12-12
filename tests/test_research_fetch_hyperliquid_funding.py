"""The research-side Hyperliquid funding fetch: scope, paging, pace, the candle archive's right of way, the count.

No test touches the network or the read door: the venue, the door, the clock and the sleep are fakes.
"""

from __future__ import annotations

import json
import re
import urllib.error

import pytest

from scripts.research import fetch_hyperliquid_funding as fhf

HOUR = fhf.HOUR_MS
T0 = fhf.SPAN_START_MS
# 2026-06-01 12:00 UTC: after the span starts, outside the factory window.
NOON = 1_780_315_200.0
RATE, PREMIUM = "0.0000125731", "-0.0003133771"
AAPL, SP500 = "xyz:AAPL", "xyz:SP500"


def _rows(symbol: str, hours: range) -> list[dict]:
    return [{"coin": symbol, "fundingRate": RATE, "premium": PREMIUM, "time": T0 + h * HOUR} for h in hours]


class Clock:
    def __init__(self, t: float = NOON):
        self.t, self.slept = t, 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        assert s > 0
        self.slept += s
        self.t += s


class Venue:
    """Answers ``fundingHistory`` oldest first, ``page`` rows at a time, and records every request and its time."""

    def __init__(self, history: dict[str, list[dict]], *, clock: Clock, page: int = 3, fail_at: int | None = None,
                 status: int = 500):
        self.history, self.clock, self.page, self.fail_at, self.status = history, clock, page, fail_at, status
        self.bodies: list[dict] = []
        self.at: list[float] = []
        self.sizes: list[int] = []

    def __call__(self, body: dict) -> tuple[int, str]:
        self.bodies.append(body)
        self.at.append(self.clock())
        if self.fail_at is not None and len(self.bodies) >= self.fail_at:
            self.sizes.append(0)
            return self.status, ""
        rows = [r for r in self.history.get(body["coin"], [])
                if body["startTime"] <= r["time"] <= body["endTime"]][: self.page]
        self.sizes.append(len(rows))
        return 200, json.dumps(rows)


class Scheduler:
    """The read door's view of an hourly fire: claimed on its grid time, recorded only once the pass has ended."""

    def __init__(self, clock: Clock, *, first: float, duration: float = 130.0, interval: float = 3600.0):
        self.clock, self.first, self.duration, self.interval, self.reads = clock, first, duration, interval, 0

    def __call__(self) -> fhf.ArchiveTimes:
        self.reads += 1
        now = self.clock()
        claimed = self.first + ((now - self.first) // self.interval) * self.interval
        last = claimed if now >= claimed + self.duration else claimed - self.interval
        return fhf.ArchiveTimes(next_run=claimed + self.interval, last_run=last, interval=self.interval)

    def fires(self, until: float) -> list[float]:
        out, t = [], self.first
        while t <= until + self.interval:
            out.append(t)
            t += self.interval
        return out


def _quiet(clock: Clock):
    """A door whose fire is always half an hour away and long settled."""
    return lambda: fhf.ArchiveTimes(next_run=clock() + 1800, last_run=clock() - 1800, interval=3600.0)


def _pace(venue, clock: Clock, door=None, **kw) -> fhf.Pace:
    return fhf.Pace(post=venue, door=door or _quiet(clock), clock=clock, sleep=clock.sleep, **kw)


def _held(cache, symbol: str) -> list[dict]:
    path = fhf.funding_path(cache, symbol)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# --- scope ----------------------------------------------------------------------------------------------------

def test_the_read_is_fixed_to_the_133_archived_names():
    assert len(fhf.SYMBOLS) == len(set(fhf.SYMBOLS)) == 133
    assert all(re.fullmatch(r"xyz:[A-Z0-9]+", s) for s in fhf.SYMBOLS)
    assert {AAPL, SP500, "xyz:OURA"} <= set(fhf.SYMBOLS)


@pytest.mark.parametrize("argv", [["--symbol", "xyz:NOPE"], ["--symbol", "BTC"], ["--skip", "flx:AAPL"]])
def test_a_symbol_outside_the_list_is_refused_before_any_request(tmp_path, capsys, argv):
    clock = Clock()
    venue = Venue({}, clock=clock)
    assert fhf.main(["--cache", str(tmp_path), *argv], pace=_pace(venue, clock)) == 2
    assert venue.bodies == [] and not (tmp_path / "hyperliquid").exists()
    assert "refused" in capsys.readouterr().err


def test_nothing_before_the_span_start_is_asked_for_or_kept(tmp_path):
    clock = Clock()
    venue = Venue({AAPL: _rows(AAPL, range(-48, 10))}, clock=clock)
    assert fhf.fill(_pace(venue, clock), fhf.funding_path(tmp_path, AAPL), symbol=AAPL,
                    now_ms=int(clock() * 1000)) == 10
    assert min(b["startTime"] for b in venue.bodies) == T0
    assert [r["time"] for r in _held(tmp_path, AAPL)] == [T0 + h * HOUR for h in range(10)]


# --- paging ---------------------------------------------------------------------------------------------------

def test_it_pages_forward_without_assuming_a_page_size_and_keeps_rows_as_served(tmp_path):
    clock = Clock()
    history = _rows(AAPL, range(8))
    venue = Venue({AAPL: history}, clock=clock, page=3)
    pace = _pace(venue, clock)
    end_ms = int(clock() * 1000)
    assert fhf.fill(pace, fhf.funding_path(tmp_path, AAPL), symbol=AAPL, now_ms=end_ms) == 8
    assert _held(tmp_path, AAPL) == history
    assert venue.sizes == [3, 3, 2, 0]                         # an empty answer is what ends a symbol
    assert [b["startTime"] for b in venue.bodies] == [T0, T0 + 2 * HOUR + 1, T0 + 5 * HOUR + 1, T0 + 7 * HOUR + 1]
    assert {(b["type"], b["coin"], b["endTime"]) for b in venue.bodies} == {("fundingHistory", AAPL, end_ms)}


def test_a_later_run_asks_only_after_the_newest_held_row_and_rewrites_nothing(tmp_path):
    clock = Clock()
    path = fhf.funding_path(tmp_path, AAPL)
    venue = Venue({AAPL: _rows(AAPL, range(5))}, clock=clock)
    fhf.fill(_pace(venue, clock), path, symbol=AAPL, now_ms=int(clock() * 1000))
    before = path.read_bytes()
    venue.history[AAPL] = _rows(AAPL, range(7))
    asked = len(venue.bodies)
    assert fhf.fill(_pace(venue, clock), path, symbol=AAPL, now_ms=int(clock() * 1000)) == 2
    assert venue.bodies[asked]["startTime"] == T0 + 4 * HOUR + 1
    assert path.read_bytes().startswith(before) and len(_held(tmp_path, AAPL)) == 7


def test_a_symbol_with_no_rows_still_leaves_a_file_so_asked_and_not_asked_differ(tmp_path):
    clock = Clock()
    fhf.fill(_pace(Venue({}, clock=clock), clock), fhf.funding_path(tmp_path, "xyz:OURA"), symbol="xyz:OURA",
             now_ms=int(clock() * 1000))
    assert fhf.count_symbol(fhf.funding_path(tmp_path, "xyz:OURA"))["rows"] == 0
    assert fhf.count_symbol(fhf.funding_path(tmp_path, AAPL)) == {"asked": False}


# --- stops ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", [429, 418, 500, 422])
def test_any_status_but_200_stops_without_retry_and_keeps_the_pages_already_written(tmp_path, capsys, status):
    clock = Clock()
    venue = Venue({AAPL: _rows(AAPL, range(9))}, clock=clock, fail_at=3, status=status)
    assert fhf.main(["--cache", str(tmp_path), "--symbol", AAPL], pace=_pace(venue, clock)) == 3
    assert len(venue.bodies) == 3 and len(_held(tmp_path, AAPL)) == 6
    assert str(status) in capsys.readouterr().err
    healthy = Venue({AAPL: _rows(AAPL, range(9))}, clock=clock)
    assert fhf.main(["--cache", str(tmp_path), "--symbol", AAPL], pace=_pace(healthy, clock)) == 0
    assert healthy.bodies[0]["startTime"] == T0 + 5 * HOUR + 1
    assert [r["time"] for r in _held(tmp_path, AAPL)] == [T0 + h * HOUR for h in range(9)]


def test_a_symbol_whose_first_request_fails_is_not_asked_and_skip_gets_the_run_past_it(tmp_path, capsys):
    clock = Clock()
    history = {"xyz:OURA": _rows("xyz:OURA", range(2)), "xyz:PANW": _rows("xyz:PANW", range(4))}

    class Ended(Venue):
        def __call__(self, body):
            if body["coin"] == "xyz:OURA":
                self.bodies.append(body)
                return 500, ""
            return super().__call__(body)

    argv = ["--cache", str(tmp_path), "--symbol", "xyz:OURA", "--symbol", "xyz:PANW"]
    venue = Ended(history, clock=clock)
    assert fhf.main(argv, pace=_pace(venue, clock)) == 3
    assert [b["coin"] for b in venue.bodies] == ["xyz:OURA"]                      # the run stopped; nothing after it
    assert not fhf.funding_path(tmp_path, "xyz:OURA").exists()
    venue = Ended(history, clock=clock)
    assert fhf.main([*argv, "--skip", "xyz:OURA"], pace=_pace(venue, clock)) == 0
    assert {b["coin"] for b in venue.bodies} == {"xyz:PANW"}
    lines: list[str] = []
    record = fhf.count(tmp_path, say=lines.append)
    assert "xyz:OURA not-asked" in lines and record["symbols"]["xyz:OURA"] == {"asked": False}
    assert record["symbols"]["xyz:PANW"]["rows"] == 4


def _bad_pages():
    good = _rows(AAPL, range(3))
    return {
        "an extra key": [{**good[0], "extra": 1}],
        "a missing key": [{k: v for k, v in good[0].items() if k != "premium"}],
        "another coin": [{**good[0], "coin": SP500}],
        "a number where the venue serves a string": [{**good[0], "fundingRate": 0.0000125}],
        "newest first": list(reversed(good)),
        "a row before the asked start": [{**good[0], "time": T0 - HOUR}],
        "a row after the asked end": [{**good[0], "time": int(NOON * 1000) + HOUR}],
        "not rows": ["fundingHistory"],
    }


@pytest.mark.parametrize("name", sorted(_bad_pages()))
def test_a_page_that_is_not_the_documented_shape_stops_and_writes_none_of_it(tmp_path, name):
    clock = Clock()
    page = _bad_pages()[name]
    pace = _pace(lambda body: (200, json.dumps(page)), clock)
    with pytest.raises(fhf.Stop):
        fhf.fill(pace, fhf.funding_path(tmp_path, AAPL), symbol=AAPL, now_ms=int(clock() * 1000))
    assert not fhf.funding_path(tmp_path, AAPL).exists()


@pytest.mark.parametrize("body", ["{\"error\": \"x\"}", "not json", "null"])
def test_an_answer_that_is_not_a_list_stops(tmp_path, body):
    clock = Clock()
    with pytest.raises(fhf.Stop, match="not a list"):
        _pace(lambda _b: (200, body), clock).get(AAPL, T0, T0 + HOUR)


def test_the_transport_is_a_bare_post_and_a_silent_venue_is_a_stop_not_a_retry(monkeypatch):
    seen = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"[]"

    def opened(request, timeout):
        seen.append(request)
        return Response()

    monkeypatch.setattr(fhf.urllib.request, "urlopen", opened)
    assert fhf.urllib_post({"type": "fundingHistory", "coin": AAPL, "startTime": T0}) == (200, "[]")
    request = seen[0]
    assert request.full_url == fhf.BASE and request.get_method() == "POST"
    assert json.loads(request.data) == {"type": "fundingHistory", "coin": AAPL, "startTime": T0}
    assert {k.lower() for k in request.headers} == {"content-type", "accept"}      # nothing that names who asks

    def silent(request, timeout):
        seen.append(request)
        raise urllib.error.URLError("unreachable")

    monkeypatch.setattr(fhf.urllib.request, "urlopen", silent)
    with pytest.raises(fhf.Stop, match="no answer"):
        fhf.urllib_post({"type": "fundingHistory", "coin": AAPL, "startTime": T0})
    assert len(seen) == 2


def test_the_factory_window_is_never_entered(tmp_path):
    clock = Clock(NOON - 3.5 * 3600)                              # 08:30 UTC
    venue = Venue({AAPL: _rows(AAPL, range(3))}, clock=clock)
    with pytest.raises(fhf.Stop, match="factory window"):
        _pace(venue, clock).get(AAPL, T0, T0 + HOUR)
    assert venue.bodies == []


# --- pace -----------------------------------------------------------------------------------------------------

def test_weight_is_the_documented_twenty_plus_one_per_twenty_rows_rounded_up():
    assert [fhf.page_weight(n) for n in (0, 1, 20, 21, 500)] == [20, 21, 21, 22, 45]
    assert fhf.WEIGHT_PER_MINUTE * 4 == fhf.VENUE_WEIGHT_PER_MINUTE


def test_no_minute_spends_more_than_the_budget_and_requests_keep_their_distance(tmp_path):
    clock = Clock()
    venue = Venue({AAPL: _rows(AAPL, range(2400))}, clock=clock, page=40)
    pace = _pace(venue, clock, per_minute=100)
    assert fhf.fill(pace, fhf.funding_path(tmp_path, AAPL), symbol=AAPL, now_ms=int(clock() * 1000)) == 2400
    spent = list(zip(venue.at, (fhf.page_weight(n) for n in venue.sizes)))
    assert len(spent) == 61
    for at, _ in spent:
        assert sum(w for t, w in spent if at - 60 < t <= at) <= 100
    gaps = [b - a for a, b in zip(venue.at, venue.at[1:])]
    assert min(gaps) >= fhf.MIN_INTERVAL_S - 1e-6 and clock.slept > 0      # float seconds at an epoch's size


def test_a_symbols_closing_empty_answer_does_not_shrink_the_next_symbols_reservation(tmp_path):
    clock = Clock()
    names = [AAPL, SP500, "xyz:TSLA"]
    venue = Venue({s: _rows(s, range(3000)) for s in names}, clock=clock, page=600)      # 50 a page: above the floor
    pace = _pace(venue, clock)
    fhf.run(pace, tmp_path, symbols=names, now_ms=int(clock() * 1000), say=lambda _line: None)
    spent = list(zip(venue.at, (fhf.page_weight(n) for n in venue.sizes)))
    assert venue.sizes == [600, 600, 600, 600, 600, 0] * 3 and pace.largest_page == 600
    for at, _ in spent[1:]:                              # after the first answer the page size is known
        assert sum(w for t, w in spent if at - 60 < t <= at) <= fhf.WEIGHT_PER_MINUTE


# --- the candle archive's right of way ------------------------------------------------------------------------

def _in_a_fire(at: float, fires: list[float]) -> bool:
    return any(f - fhf.ARCHIVE_BEFORE_S <= at < f + fhf.ARCHIVE_AFTER_S for f in fires)


def test_over_hours_of_fetching_no_request_lands_around_an_archive_fire(tmp_path):
    clock = Clock()
    door = Scheduler(clock, first=NOON - 3600 + 17 * 60)           # fires at :17 past each hour
    venue = Venue({AAPL: _rows(AAPL, range(3000))}, clock=clock, page=1)
    pace = _pace(venue, clock, door=door)
    assert fhf.fill(pace, fhf.funding_path(tmp_path, AAPL), symbol=AAPL, now_ms=int(clock() * 1000)) == 3000
    fires = door.fires(clock())
    assert clock() - NOON > 3 * 3600, "the run must cross several fires for this to mean anything"
    assert not [at for at in venue.at if _in_a_fire(at, fires)]
    assert pace.held_s >= 3 * (fhf.ARCHIVE_BEFORE_S + fhf.ARCHIVE_AFTER_S) - 60
    assert door.reads < len(venue.at) / 5, "the door is read when a check is due, not before every request"


@pytest.mark.parametrize("offset,why", [(-60.0, "a fire is due in a minute"), (30.0, "a fire is running"),
                                        (200.0, "a fire has just ended")])
def test_a_run_started_near_a_fire_waits_for_it_to_settle(offset, why):
    fire = NOON + 1800
    clock = Clock(fire + offset)
    venue = Venue({AAPL: _rows(AAPL, range(1))}, clock=clock)
    _pace(venue, clock, door=Scheduler(clock, first=fire - 3600)).get(AAPL, T0, T0 + HOUR)
    assert venue.at[0] >= fire + fhf.ARCHIVE_AFTER_S, why
    assert venue.at[0] < fire + fhf.ARCHIVE_AFTER_S + 2 * fhf.ARCHIVE_POLL_S


def test_a_fire_that_never_settles_and_a_silent_door_both_stop_with_no_request():
    clock = Clock()
    venue = Venue({AAPL: _rows(AAPL, range(1))}, clock=clock)
    stuck = lambda: fhf.ArchiveTimes(next_run=clock() + 1800, last_run=None, interval=3600.0)      # noqa: E731
    with pytest.raises(fhf.Stop, match="not settled"):
        _pace(venue, clock, door=stuck).get(AAPL, T0, T0 + HOUR)
    assert clock.slept <= fhf.ARCHIVE_MAX_HOLD_S

    def silent():
        raise fhf.Stop("the read door did not answer")

    with pytest.raises(fhf.Stop, match="did not answer"):
        _pace(venue, clock, door=silent).get(AAPL, T0, T0 + HOUR)
    assert venue.bodies == []


def test_the_door_reply_is_read_strictly():
    row = {"kind": "candle_archive", "interval_seconds": 3600, "next_run_at": "2026-12-12T09:59:39Z",
           "last_run_at": "2026-12-12T09:00:04Z"}
    reply = {"ok": True, "data": {"enabled": [{"kind": "crypto_pipeline"}, row]}}
    times = fhf.archive_times(reply)
    assert times.interval == 3600.0 and times.next_run - times.last_run == 59 * 60 + 35
    assert fhf.archive_times({"ok": True, "data": {"enabled": [{**row, "last_run_at": None}]}}).last_run is None
    for broken in ({"ok": False, "data": {"enabled": [row]}}, {"ok": True, "data": {"enabled": []}},
                   {"ok": True, "data": {"enabled": [row, row]}}, {"ok": True, "data": {}}, None,
                   {"ok": True, "data": {"enabled": [{**row, "next_run_at": "soon"}]}},
                   {"ok": True, "data": {"enabled": [{"kind": "candle_archive"}]}}):
        with pytest.raises(fhf.Stop):
            fhf.archive_times(broken)


# --- output and the count -------------------------------------------------------------------------------------

def test_a_run_and_a_count_print_names_counts_times_and_hashes_and_never_a_value(tmp_path, capsys):
    clock = Clock()
    venue = Venue({AAPL: _rows(AAPL, range(30)), SP500: _rows(SP500, range(5))}, clock=clock, page=7)
    assert fhf.main(["--cache", str(tmp_path), "--symbol", AAPL, "--symbol", SP500, "--skip", SP500],
                    pace=_pace(venue, clock)) == 0
    assert {b["coin"] for b in venue.bodies} == {AAPL}                          # a skipped symbol is never asked
    assert fhf.main(["--cache", str(tmp_path), "--count"]) == 0
    out = "".join(capsys.readouterr())
    assert "funding xyz:AAPL: +30 (2026-01-08T00:00:00Z..2026-01-09T05:00:00Z, 30 row(s) held)" in out
    assert "1 symbol(s) asked, 1 skipped, largest answer 7 row(s)" in out and "xyz:SP500 not-asked" in out
    for leak in (RATE, PREMIUM, RATE.lstrip("0."), PREMIUM.lstrip("-0."), "fundingRate", "premium"):
        assert leak not in out
    assert fhf.main(["--cache", str(tmp_path), "--count", "--symbol", AAPL]) == 2    # the count is always all of them


def test_the_count_reports_what_was_registered(tmp_path):
    clock = Clock()
    hours = [0, 1, 2, 2, 5, 6, 10]                      # one doubled hour, holes of two and three hours
    venue = Venue({AAPL: _rows(AAPL, hours)}, clock=clock, page=50)
    fhf.fill(_pace(venue, clock), fhf.funding_path(tmp_path, AAPL), symbol=AAPL, now_ms=int(clock() * 1000))
    lines: list[str] = []
    record = fhf.count(tmp_path, say=lines.append)
    aapl = record["symbols"][AAPL]
    assert (aapl["rows"], aapl["hours"], aapl["missing_hours"], aapl["largest_gap_hours"],
            aapl["rows_beyond_one_an_hour"]) == (7, 6, 5, 3, 1)
    assert (aapl["first_ms"], aapl["last_ms"]) == (T0, T0 + 10 * HOUR)
    assert lines[0].split() == ["symbol", "rows", "first", "last", "hours", "missing_hours", "largest_gap_hours",
                                "rows_beyond_one_an_hour", "sha256"]
    assert "pooled: 133 symbol(s), 1 asked, 1 with rows, 7 row(s), 5 missing hour(s)" in lines
    assert sum(1 for line in lines if line.endswith("not-asked")) == 132
    assert json.loads(fhf.counts_path(tmp_path).read_text(encoding="utf-8"))["combined_sha256"] == \
        record["combined_sha256"]


def test_a_later_count_shows_whether_the_rows_counted_before_are_still_the_same_rows(tmp_path):
    clock = Clock()
    path = fhf.funding_path(tmp_path, AAPL)
    venue = Venue({AAPL: _rows(AAPL, range(4))}, clock=clock)
    fhf.fill(_pace(venue, clock), path, symbol=AAPL, now_ms=int(clock() * 1000))
    quiet = lambda _line: None                                                  # noqa: E731
    first = fhf.count(tmp_path, say=quiet)
    venue.history[AAPL] = _rows(AAPL, range(6))
    fhf.fill(_pace(venue, clock), path, symbol=AAPL, now_ms=int(clock() * 1000))
    topped = fhf.count(tmp_path, say=quiet)
    assert topped["earlier_rows_changed"] == [] and topped["symbols"][AAPL]["earlier_rows_unchanged"] is True
    assert topped["combined_sha256"] != first["combined_sha256"]                # a top-up is a new state, said so
    rows = path.read_text(encoding="utf-8").splitlines()
    rows[1] = rows[1].replace(RATE, "0.0")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert fhf.count(tmp_path, say=quiet)["earlier_rows_changed"] == [AAPL]
    assert len(fhf.counts_path(tmp_path).read_text(encoding="utf-8").splitlines()) == 3
