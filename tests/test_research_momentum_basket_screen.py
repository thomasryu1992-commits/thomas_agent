"""The momentum basket screen (MOMENTUM_BASKET_V0.1, Thomas 2026-11-10): the one change (inverse-volatility
sizing), coverage before any return, the fixed window and the verdict's edges. Synthetic markets only."""

from __future__ import annotations

import json
import math
import statistics
from datetime import date, datetime, timedelta, timezone

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import momentum_basket_screen as mb

W0, W1 = mb.SCREEN_WINDOW
FIRST = date(2026, 9, 1)
N = 40


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


def _asked(**change) -> dict[str, tuple[date, int]]:
    """Every month the screen reads, asked again on the first day that counts, every listed file fetched."""
    asks = {m.strftime("%Y-%m"): (mb._month_end(m) + timedelta(days=mb.ASK_LAG_DAYS), 0)
            for m in mb.months_read(W0, W1)}
    return {**asks, **change}


def _screen(market, funding_months=frozenset(), *, asks="every month"):
    """The screen with every month asked again, unless a test says what the record holds."""
    return mb.screen(market, funding_months, _asked() if asks == "every month" else asks)


def _market(*, flip: bool = False, last: date = W1, symbols: int = N) -> xsb.Market:
    """``symbols`` coins with volume falling by index. Coin ``i`` drifts by ``(i − 19.5) × 0.05%`` a day with a
    wiggle that differs by coin; with ``flip`` the drift changes sign every 30 days, so last month's winners lose."""
    market = xsb.Market()
    days = [FIRST + timedelta(days=k) for k in range((last - FIRST).days + 1)]
    for i in range(symbols):
        name = f"S{i:02d}USDT"
        drift, wiggle = (i - 19.5) * 0.0005, 0.002 + 0.001 * (i % 5)
        level, bars = 100.0, {}
        for k, day in enumerate(days):
            sign = -1.0 if flip and (k // 30) % 2 else 1.0
            close = level * math.exp(sign * drift + (wiggle if k % 2 else -wiggle))
            bars[day] = xsb.Bar(open=level, close=close, quote_volume=1000.0 - i)
            level = close
        market.bars[name] = bars
        market.funding[name] = [(_ms(day) + 8 * 3_600_000, 0.0001) for day in days]
    return market


def test_the_window_is_the_registered_one_and_cannot_be_moved():
    assert mb.SCREEN_WINDOW == (date(2027, 1, 4), date(2027, 4, 30))   # moved 2026-12-08, before any day of it
    assert (W0 - timedelta(days=1)).weekday() == xsb.SUNDAY      # the first basket is decided the day before
    with pytest.raises(SystemExit):
        mb.main(["run", "--start", "2026-12-01"])


def test_volatility_is_the_spread_of_the_thirty_daily_returns_or_nothing():
    market = _market()
    day = date(2027, 1, 31)
    bars = market.bars["S03USDT"]
    returns = [bars[day - timedelta(days=k)].close / bars[day - timedelta(days=k + 1)].close - 1 for k in range(30)]
    assert mb.trailing_vol(market, "S03USDT", day) == pytest.approx(statistics.stdev(returns))
    assert mb.VOL_LOOKBACK_DAYS == 30 and mb.MIN_VOL_RETURNS == 20
    for k in range(12):                                           # 11 closes gone leave fewer than 20 returns
        bars.pop(day - timedelta(days=2 * k + 1), None)
    assert mb.trailing_vol(market, "S03USDT", day) is None
    flat = xsb.Market(bars={"F": {day - timedelta(days=k): xsb.Bar(1.0, 1.0, 1.0) for k in range(40)}})
    assert mb.trailing_vol(flat, "F", day) is None


def test_the_baskets_are_s_mom30s_and_only_the_sizing_changes():
    market = _market()
    day = date(2027, 1, 31)
    members = xsb.universe_at(market, date(2027, 1, 1), top_n=mb.TOP_N)
    equal = xsb.target_weights(market, members, day, mb.SIGNAL)
    sized = mb.vol_weights(market, members, day, mb.SIGNAL)
    assert set(sized) == set(equal) and len(sized) == 12
    longs = {s: w for s, w in sized.items() if w > 0}
    shorts = {s: w for s, w in sized.items() if w < 0}
    assert {s for s, w in equal.items() if w > 0} == set(longs)
    assert sum(longs.values()) == pytest.approx(1.0) and sum(shorts.values()) == pytest.approx(-1.0)
    a, b = sorted(longs)[:2]
    assert longs[a] / longs[b] == pytest.approx(mb.trailing_vol(market, b, day) / mb.trailing_vol(market, a, day))
    assert len({round(w, 9) for w in longs.values()}) > 1         # not equal weights


def test_a_member_without_a_volatility_is_not_ranked():
    market = _market()
    day = date(2027, 1, 31)
    members = xsb.universe_at(market, date(2027, 1, 1), top_n=mb.TOP_N)
    best = max(xsb.target_weights(market, members, day, mb.SIGNAL).items(), key=lambda kv: kv[1])[0]
    for k in range(12):
        market.bars[best].pop(day - timedelta(days=2 * k + 1), None)
    assert best not in mb.vol_weights(market, members, day, mb.SIGNAL)


def test_persistent_winners_are_kept_and_the_judged_run_is_the_sized_one():
    market = _market()
    out = _screen(market)
    row = out["strategies"]["M"]
    assert out["status"] == mb.JUDGED and row["verdict"] == mb.KEEP and row["mean_bps_per_day"] > 0
    assert row["days"] == (W1 - W0).days + 1                       # held from the window's first day
    monthly = mb.universes(market, W0, W1)
    direct = xsb.simulate(market, mb.SIGNAL, monthly, start=W0, end=W1, weigher=mb.vol_weights)
    assert min(direct["daily"]) == W0
    assert row["mean_bps_per_day"] == pytest.approx(
        statistics.fmean(v["net"] for v in direct["daily"].values()) * 10_000, abs=1e-3)
    assert out["shown_only"]["equal_weight"]["mean_bps_per_day"] != row["mean_bps_per_day"]
    assert isinstance(out["shown_only"]["random_baskets_mean_bps_per_day"], float)


def test_winners_that_reverse_every_month_are_dropped():
    row = _screen(_market(flip=True))["strategies"]["M"]
    assert row["mean_bps_per_day"] < 0 and row["verdict"] == mb.DROP


def test_a_window_without_a_basket_is_dropped(monkeypatch):
    monkeypatch.setattr(mb, "TOP_N", 2)                            # two members cannot make a basket
    row = _screen(_market())["strategies"]["M"]
    assert row["days"] == 0 and row["mean_bps_per_day"] == 0 and row["verdict"] == mb.DROP


def test_bars_after_the_window_do_not_change_the_result():
    inside = _screen(_market())["strategies"]["M"]
    beyond = _screen(_market(last=W1 + timedelta(days=20)))["strategies"]["M"]
    assert beyond == inside and inside["forced_closes"] == 12      # every leg ends at the last day's close


def _assert_not_yet_without_returns(out: dict) -> None:
    assert out["status"] == mb.NOT_YET
    assert set(out) == {"spec", "model", "signal", "top_n", "window", "strategies_screened", "status", "short"}


def test_klines_short_of_the_last_day_are_not_yet():
    out = _screen(_market(last=W1 - timedelta(days=1)))
    _assert_not_yet_without_returns(out)
    assert out["short"] == ["klines through 2027-04-29"]


def test_a_month_with_too_few_perps_is_not_yet():
    market = _market()
    for name in list(market.bars)[5:]:
        market.bars[name] = {d: b for d, b in market.bars[name].items() if not (d.year == 2027 and d.month == 3)}
    out = _screen(market)
    _assert_not_yet_without_returns(out)
    assert out["short"] == ["klines 2027-03: 5 perps"]


def test_a_members_missing_funding_month_is_not_yet_and_named():
    market = _market()
    april = (_ms(date(2027, 4, 1)), _ms(date(2027, 5, 1)))
    market.funding["S04USDT"] = [(t, r) for t, r in market.funding["S04USDT"] if not april[0] <= t < april[1]]
    out = _screen(market)
    _assert_not_yet_without_returns(out)
    assert out["short"] == ["S04USDT funding 2027-04: 30 day(s)"]
    assert "S04USDT" in mb.funding_plan(market, W0, W1)["2027-04"]
    assert sorted(mb.funding_plan(market, W0, W1)) == ["2027-01", "2027-02", "2027-03", "2027-04"]


def _judged(market, **kw):
    return _screen(market, **kw)["strategies"]


def test_a_member_delisted_inside_the_window_no_longer_holds_the_screen_at_not_yet():
    # Amended 2026-11-11: a delisted coin keeps flat zero-volume bars and its funding files stop (HIFIUSDT, 2025-10).
    market = _market()
    cut = date(2027, 4, 20)
    bars = market.bars["S05USDT"]
    for d in [d for d in bars if d >= cut]:
        bars[d] = xsb.Bar(open=1.0, close=1.0, quote_volume=0.0)
    market.funding["S05USDT"] = [(t, r) for t, r in market.funding["S05USDT"] if t < _ms(cut)]
    out = _screen(market)
    assert out["status"] == mb.JUDGED and out["excused_funding_days"] == 0


def test_a_traded_day_without_funding_is_excused_only_when_the_months_file_is_on_disk():
    def without_a_day():
        market = _market()
        day = _ms(date(2027, 3, 9))
        market.funding["S06USDT"] = [(t, r) for t, r in market.funding["S06USDT"] if not day <= t < day + 86_400_000]
        return market

    assert _screen(without_a_day())["short"] == ["S06USDT funding 2027-03: 1 day(s)"]
    asked = _screen(without_a_day(), funding_months={("S06USDT", "2027-03")})
    assert asked["status"] == mb.JUDGED and asked["excused_funding_days"] == 1
    assert _judged(without_a_day(), funding_months={("S06USDT", "2027-03")}) != {}     # a verdict, not a shortfall


def test_a_leg_held_into_the_next_month_needs_that_weeks_funding():
    def guest_without(day):                                        # heavy volume through December only
        market = _market()
        bars = market.bars["S35USDT"]
        for d, b in list(bars.items()):
            bars[d] = xsb.Bar(open=b.open, close=b.close, quote_volume=5000.0 if d < date(2027, 1, 1) else 1.0)
        start = _ms(day)
        market.funding["S35USDT"] = [(t, r) for t, r in market.funding["S35USDT"] if not start <= t < start + 86_400_000]
        return market

    table = mb.universes(guest_without(date(2027, 2, 3)), W0, W1)
    assert "S35USDT" in table[date(2027, 1, 1)] and "S35USDT" not in table[date(2027, 2, 1)]
    assert _screen(guest_without(date(2027, 2, 3)))["short"] == ["S35USDT funding 2027-02: 1 day(s)"]
    assert _screen(guest_without(date(2027, 2, 12)))["status"] == mb.JUDGED      # past the held-over week
    assert "S35USDT" in mb.funding_plan(guest_without(date(2027, 2, 3)), W0, W1)["2027-02"]


def test_the_amended_coverage_does_not_move_the_judged_numbers():
    market = _market()
    plain = _screen(market)
    cut = xsb.Market(bars={s: {d: b for d, b in bars.items() if d <= W1} for s, bars in market.bars.items()},
                     funding=market.funding, contract_types=market.contract_types)
    direct = xsb.simulate(cut, mb.SIGNAL, mb.universes(market, W0, W1), start=W0, end=W1, weigher=mb.vol_weights)
    assert plain["strategies"]["M"]["sum_pct"] == round(sum(v["net"] for v in direct["daily"].values()) * 100, 4)
    assert _judged(_market(), funding_months={("S01USDT", "2027-03")}) == plain["strategies"]
    assert plain["excused_funding_days"] == 0


def test_funding_of_a_coin_outside_the_universe_is_not_asked_for():
    market = _market()
    market.funding["S39USDT"] = []                                 # ranked 40th by volume: never a member
    assert _screen(market)["status"] == mb.JUDGED


def test_an_archive_wide_hole_blocks():
    market = _market()
    hole = date(2027, 3, 17)
    for bars in market.bars.values():
        bars.pop(hole)
    with pytest.raises(mb.Hole, match="2027-03-17"):
        _screen(market)


# --- asked again a week after the month ended (added 2026-12-04, before the window opened) -------------------

def test_the_months_read_start_with_the_one_that_ranks_the_first_universe():
    assert [m.strftime("%Y-%m") for m in mb.months_read(W0, W1)] == [
        "2026-12", "2027-01", "2027-02", "2027-03", "2027-04"]
    assert mb.ASK_LAG_DAYS == 7
    assert min(mb.universes(_market(), W0, W1)) == date(2027, 1, 1)    # no universe before the first basket's is named
    # the first basket's universe (January's) is ranked on December's last thirty days and needs its last bar
    market = _market()
    assert "S03USDT" in mb.universes(market, W0, W1)[date(2027, 1, 1)]
    del market.bars["S03USDT"][date(2026, 12, 31)]
    assert "S03USDT" not in mb.universes(market, W0, W1)[date(2027, 1, 1)]


def test_without_a_record_no_month_was_asked_again_and_nothing_is_judged():
    for nothing in (None, {}):
        out = mb.screen(_market(), frozenset(), nothing)
        _assert_not_yet_without_returns(out)
        assert out["short"] == [
            "klines 2026-12: not asked again on or after 2027-01-07 (last asked None)",
            "klines 2027-01: not asked again on or after 2027-02-07 (last asked None)",
            "klines 2027-02: not asked again on or after 2027-03-07 (last asked None)",
            "klines 2027-03: not asked again on or after 2027-04-07 (last asked None)",
            "klines 2027-04: not asked again on or after 2027-05-07 (last asked None)"]
    assert mb.screen(_market())["status"] == mb.NOT_YET              # the default is no record, never an excuse


def test_the_first_ranking_month_needs_its_record_too():
    asks = _asked()
    del asks["2026-12"]
    out = _screen(_market(), asks=asks)
    _assert_not_yet_without_returns(out)
    assert out["short"] == ["klines 2026-12: not asked again on or after 2027-01-07 (last asked None)"]


def test_an_ask_counts_from_the_months_last_day_plus_seven_by_date():
    day_six = _screen(_market(), asks=_asked(**{"2027-03": (date(2027, 4, 6), 0)}))
    _assert_not_yet_without_returns(day_six)
    assert day_six["short"] == ["klines 2027-03: not asked again on or after 2027-04-07 (last asked 2027-04-06)"]
    assert _screen(_market(), asks=_asked(**{"2027-03": (date(2027, 4, 7), 0)}))["status"] == mb.JUDGED
    assert _screen(_market(), asks=_asked(**{"2027-03": (date(2027, 6, 20), 0)}))["status"] == mb.JUDGED


def test_an_ask_that_left_listed_files_unfetched_does_not_count():
    out = _screen(_market(), asks=_asked(**{"2027-04": (date(2027, 5, 9), 2)}))
    _assert_not_yet_without_returns(out)
    assert out["short"] == ["klines 2027-04: 2 listed file(s) not fetched"]


def _partly_fetched_march():
    """March's files are on disk for 32 of the 40 perps: eight members' are not (20% of the archive, under the
    hole rule's quarter, and more than thirty perps still have a bar that month)."""
    market = _market()
    for i in range(2, 26, 3):
        bars = market.bars[f"S{i:02d}USDT"]
        for d in [d for d in bars if (d.year, d.month) == (2027, 3)]:
            del bars[d]
    return market


def test_a_partly_fetched_month_is_not_judged_before_it_is_asked_again():
    # 2026-12-02: the archive held 719 of November's 886 perp files at 10:00Z. A perp without its month file reads
    # as delisted: out of the next ranking, its leg closed where the bars stop. The older rules pass such a month.
    whole = _screen(_market())["strategies"]["M"]
    looks_covered = _screen(_partly_fetched_march())       # what the rules before this one made of it
    assert looks_covered["status"] == mb.JUDGED
    assert looks_covered["strategies"]["M"]["forced_closes"] > whole["forced_closes"]
    assert "S02USDT" not in mb.universes(_partly_fetched_march(), W0, W1)[date(2027, 4, 1)]
    on_the_second = _screen(_partly_fetched_march(), asks=_asked(**{"2027-03": (date(2027, 4, 2), 0)}))
    _assert_not_yet_without_returns(on_the_second)
    assert on_the_second["short"] == [
        "klines 2027-03: not asked again on or after 2027-04-07 (last asked 2027-04-02)"]


def test_the_asked_again_rule_does_not_move_the_judged_numbers():
    market = _market()
    judged = _screen(market)
    cut = xsb.Market(bars={s: {d: b for d, b in bars.items() if d <= W1} for s, bars in market.bars.items()},
                     funding=market.funding, contract_types=market.contract_types)
    direct = xsb.simulate(cut, mb.SIGNAL, mb.universes(market, W0, W1), start=W0, end=W1, weigher=mb.vol_weights)
    assert judged["strategies"]["M"]["sum_pct"] == round(sum(v["net"] for v in direct["daily"].values()) * 100, 4)
    later = _screen(_market(), asks={m: (day + timedelta(days=40), 0) for m, (day, _) in _asked().items()})
    assert later == judged                                            # how late the ask was changes nothing


def test_the_record_is_read_as_utc_days_and_an_unreadable_one_is_no_record(tmp_path):
    path = tmp_path / mb.ASKS_FILENAME
    assert mb.read_month_asks(tmp_path) == {}                         # no file
    for unreadable in ("not json", "[]", json.dumps({"fundingRate": {}}), json.dumps({xsb.KLINES_KIND: [1, 2]})):
        path.write_text(unreadable)
        assert mb.read_month_asks(tmp_path) == {}
    path.write_text(json.dumps({xsb.KLINES_KIND: {
        "2026-12": {"asked_at": "2027-01-07T10:02:11Z", "symbols": 915, "kept": 3, "present": 883, "missing": 0},
        "2027-01": {"asked_at": "2027-02-07T00:30:00+02:00", "missing": 1},     # still the 6th in UTC
        "2027-02": {"asked_at": "2027-03-09T10:00:00Z"},                         # no count of what was left
        "2027-03": {"asked_at": "the ninth", "missing": 0},
        "2027-06": {"asked_at": "2027-07-09T10:00:00", "missing": 0},           # no offset: whose clock?
        "2027-04": {"asked_at": "2027-05-09T10:00:00Z", "missing": True},
        "2027-05": "2027-06-09"}}))
    assert mb.read_month_asks(tmp_path) == {"2026-12": (date(2027, 1, 7), 0), "2027-01": (date(2027, 2, 6), 1)}


def _record(archive, asks) -> None:
    (archive / mb.ASKS_FILENAME).write_text(json.dumps({xsb.KLINES_KIND: {
        month: {"asked_at": f"{day.isoformat()}T10:00:00Z", "missing": missing}
        for month, (day, missing) in asks.items()}}))


def test_plan_and_run_read_the_record_beside_the_contract_types(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(mb.xsb, "read_contract_types", lambda archive: ({}, "2027-06-10T00:00:00Z"))
    monkeypatch.setattr(mb.xsb, "load_market", lambda archive: _market())
    monkeypatch.setattr(mb.xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(mb.xsb, "provenance", lambda: {})
    where = ["--archive", str(tmp_path)]
    assert mb.main(["plan", *where]) == mb.EXIT_OK
    plan = json.loads(capsys.readouterr().out)
    short = plan["short"]
    assert len(short) == 5 and all("not asked again" in line for line in short)
    assert plan["funding"] is None                 # no member is named from a month that may still be filling
    assert mb.main(["run", "--json", *where]) == mb.EXIT_OK
    assert json.loads(capsys.readouterr().out)["status"] == mb.NOT_YET
    _record(tmp_path, _asked())
    assert mb.main(["plan", *where]) == mb.EXIT_OK
    plan = json.loads(capsys.readouterr().out)
    assert plan["short"] == [] and sorted(plan["funding"]) == ["2027-01", "2027-02", "2027-03", "2027-04"]
    assert mb.main(["run", "--json", *where]) == mb.EXIT_OK
    assert json.loads(capsys.readouterr().out)["status"] == mb.JUDGED


def test_it_refuses_outside_the_sandbox(monkeypatch, capsys):
    monkeypatch.setattr(mb.xsb, "_in_sandbox", lambda: False)
    assert mb.main(["run"]) == mb.EXIT_USAGE
    assert "sandbox" in capsys.readouterr().err
