"""The top-10 book and the one measurement of its null (STRATEGY_DISCOVERY_LOOP_V0.1 sections 217 - 224)."""

from __future__ import annotations

import json
import math
import statistics
from datetime import date, timedelta

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import strategy_ladder as sl
from scripts.research import top10_book as tb
from scripts.research import top10_door as td

WORLD_SPAN = (date(2021, 7, 1), date(2022, 6, 30))
SUNDAY = date(2021, 9, 5)


def _stamp(day: date) -> int:
    return int((day - date(1970, 1, 1)).total_seconds() * 1000) + 3600 * 1000


def _world(*, coins: int = 12, wild: tuple[str, ...] = (), rate: dict[str, float] | None = None):
    """Bitcoin and ``coins`` others from 2021-01, each on its own cycle, volume falling with the index. ``wild``
    coins jump 60% on the 1st and 15th of each month; ``rate`` is a daily funding."""
    start, end = date(2021, 1, 1), date(2022, 7, 8)
    days = [start + timedelta(days=k) for k in range((end - start).days + 1)]
    names = ["BTCUSDT"] + [f"C{i:02d}USDT" for i in range(coins)]
    bars = {}
    for i, symbol in enumerate(names):
        price, out = 100.0, {}
        for k, day in enumerate(days):
            move = 0.01 * math.sin(k / (3 + i)) + 0.004 * math.cos(k * (i + 1) / 7)
            if symbol in wild and day.day in (1, 15):
                move = 0.6
            out[day] = xsb.Bar(open=price, close=price * (1 + move), quote_volume=1e9 - i * 1e6)
            price *= 1 + move
        bars[symbol] = out
    funding = {s: [(_stamp(day), (rate or {}).get(s, 0.00001)) for day in days] for s in names}
    return xsb.Market(bars=bars, funding=funding), names


def _by_index(market, symbol, day):
    return 5.5 if symbol == "BTCUSDT" else float(int(symbol[1:3]))


def test_the_books_values_are_its_own_and_the_shared_ones_are_untouched():
    assert (tb.MIN_NAMES, tb.NAME_CAP, tb.TARGET_VOLATILITY) == (6, 0.40, 0.15)
    assert (tb.STAND_SHARE, tb.STAND_YEARS, tb.NULLS, tb.NULL_SEED) == (0.80, (2021, 2022, 2023, 2024), 600, 8000)
    assert (sl.lab.MIN_NAMES, sl.MIN_SIDE, sl.NAME_CAP) == (8, 4, 0.10), "the recorded books are built as before"
    assert tb.NULL_SEED != td.NULL_SEED, "not the door's null"


def test_a_sides_shares_follow_one_over_volatility_under_the_cap():
    alike = tb.inverse_volatility_shares(dict.fromkeys("abcde", 1.0))
    assert alike == pytest.approx(dict.fromkeys("abcde", 0.2))
    five = tb.inverse_volatility_shares({"quiet": 0.5, "b": 1.0, "c": 1.0, "d": 1.0, "e": 1.0})
    assert five["quiet"] == pytest.approx(1 / 3) and five["b"] == pytest.approx(1 / 6), "half the volatility, twice the money"
    four = tb.inverse_volatility_shares({"quiet": 0.5, "b": 1.0, "c": 1.0, "d": 1.0})
    assert four["quiet"] == pytest.approx(0.40), "exactly at the cap with four a side"
    three = tb.inverse_volatility_shares({"quiet": 0.5, "b": 1.0, "c": 1.0})
    assert three == pytest.approx({"quiet": 0.40, "b": 0.30, "c": 0.30}), "the cap binds and the rest share what is left"
    two_quiet = tb.inverse_volatility_shares({"q1": 0.1, "q2": 0.1, "c": 1.0})
    assert two_quiet == pytest.approx({"q1": 0.40, "q2": 0.40, "c": 0.20}), "two capped names leave the third the remainder"
    for shares in (alike, five, four, three, two_quiet):
        assert sum(shares.values()) == pytest.approx(1.0) and max(shares.values()) <= tb.NAME_CAP + 1e-9
    assert tb.inverse_volatility_shares({}) == {}
    assert tb.inverse_volatility_shares({"a": 1.0, "b": 3.0}) == {"a": 0.5, "b": 0.5}, "two names cannot meet the cap: equal"


def test_the_week_is_long_above_the_middle_rank_and_flat_under_six_names():
    nine = {f"N{i}USDT": float(i) for i in range(9)}
    weights, parts = tb.book_weights(nine, dict.fromkeys(nine, 1.0), dict.fromkeys(nine, 1.0), long_high=True)
    assert parts["names"] == 9 and parts["held"] == 8 and "N4USDT" not in weights, "the exact middle of an odd count sits out"
    assert all(weights[f"N{i}USDT"] == pytest.approx(0.25) for i in range(5, 9)) and weights["N0USDT"] == pytest.approx(-0.25)
    low, _ = tb.book_weights(nine, dict.fromkeys(nine, 1.0), dict.fromkeys(nine, 1.0), long_high=False)
    assert low["N0USDT"] == pytest.approx(0.25) and low["N8USDT"] == pytest.approx(-0.25), "the other side of the same ranking"
    six = {f"N{i}USDT": float(i) for i in range(6)}
    assert tb.book_weights(six, dict.fromkeys(six, 1.0), dict.fromkeys(six, 1.0), long_high=True)[1]["held"] == 6
    five = {f"N{i}USDT": float(i) for i in range(5)}
    assert tb.book_weights(five, dict.fromkeys(five, 1.0), dict.fromkeys(five, 1.0), long_high=True) == ({}, {}), "under six: flat"
    no_beta = {**dict.fromkeys(six, 1.0), "N5USDT": None}
    assert tb.book_weights(six, dict.fromkeys(six, 1.0), no_beta, long_high=True) == ({}, {}), "a name without a beta is not ranked"


def test_the_offset_lands_on_bitcoins_own_seat_and_can_pass_the_cap():
    names = ["BTCUSDT"] + [f"C{i}USDT" for i in range(9)]
    values = {s: float(i) for i, s in enumerate(names)}                               # Bitcoin ranks lowest: a short
    vols = {s: (0.5 if s == "BTCUSDT" else 1.0) for s in names}
    betas = {s: (1.0 if s == "BTCUSDT" else 1.5) for s in names}
    weights, parts = tb.book_weights(values, vols, betas, long_high=True)
    ranked = -1 / 3                                                                    # a third of five: half the volatility
    leftover = 1.5 * 1.0 + ranked * 1.0 - (2 / 3) * 1.5                                # the longs, Bitcoin, the other shorts
    assert weights["BTCUSDT"] == pytest.approx(ranked - leftover) and parts["hedge"] == pytest.approx(abs(leftover))
    assert parts["bitcoin"] == pytest.approx(abs(weights["BTCUSDT"])) and parts["bitcoin"] > tb.NAME_CAP, "past the cap, as registered"
    assert sum(w * betas[s] for s, w in weights.items()) == pytest.approx(0.0), "no sensitivity to Bitcoin is left"
    alts = {s: float(i) for i, s in enumerate(names[1:])}
    only, parts_only = tb.book_weights(alts, dict.fromkeys(alts, 1.0), dict.fromkeys(alts, 1.2), long_high=True)
    assert "BTCUSDT" in only and parts_only["names"] == 9, "Bitcoin out of the ranking that week is still the offset"


def test_the_book_keeps_tail_out_and_has_no_funding_filter():
    market, names = _world(coins=9, wild=("C00USDT",), rate={"C08USDT": 0.002, "C07USDT": 0.0001})
    log: list = []
    weights = tb.book(_by_index, lambda _day: 1, log)(market, names[:10], SUNDAY, "x")
    assert "C00USDT" not in weights, "the wild coin is tail"
    assert "C08USDT" not in weights, "the hottest funding of ten is tail too (the one funding-based exclusion left)"
    assert weights["C07USDT"] > 0, "a long that pays funding is held: there is no funding filter"
    assert log[0][0] == SUNDAY and log[0][1]["names"] == 8 and log[0][1]["held"] == 8
    assert tb.book(_by_index, lambda _day: 0)(market, names[:10], SUNDAY, "x") == {}, "no direction, no book"
    assert tb.book(_by_index, lambda _day: 1, log)(market, (), SUNDAY, "x") == {} and len(log) == 1, "a month without ten is not a decision"


def test_standing_counts_the_weeks_and_the_names_and_reads_no_return():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    quiet = tb.standing(market, monthly, _by_index, WORLD_SPAN)
    sundays = sum(1 for k in range((WORLD_SPAN[1] - WORLD_SPAN[0]).days) if (WORLD_SPAN[0] + timedelta(days=k)).weekday() == 6)
    assert sum(y["decisions"] for y in quiet["years"].values()) == sundays
    assert all(y["stood"] == y["decisions"] and y["names"] == {"10": y["stood"]} and y["held"] == {"10": y["stood"]}
               for y in quiet["years"].values())
    assert quiet["passes"] is False, "the registered years are 2021 - 2024"
    rough, _ = _world(wild=tuple(f"C{i:02d}USDT" for i in range(5)))
    flat = tb.standing(rough, td.monthly_top10(rough, WORLD_SPAN), _by_index, WORLD_SPAN)
    assert all(y["stood"] == 0 and y["share"] == 0.0 for y in flat["years"].values()), "five wild of ten: under six names"


def test_one_book_keeps_its_months_and_reads_volatility_on_the_months_the_sharpe_reads():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    row = tb.one_book(market, monthly, td.planted(monthly, 1.0, 3, "fixed"), WORLD_SPAN)
    months = row["monthly_net"]
    assert len(months) == 12 and row["long"] == "high" and row["stood_share"] == 1.0
    assert row["annual_volatility"] == statistics.stdev(months) * math.sqrt(12) / sl.bs.POSITION_TOTAL
    assert row["annual_sharpe"] == round(statistics.fmean(months) / statistics.stdev(months) * math.sqrt(12), 3), "the same months"
    assert set(row["volatility_by_year"]) == {"2021", "2022"}
    assert row["volatility_by_year"]["2021"] == tb.annual_volatility(months[:6])
    assert row["hedge_mean"] >= 0 and row["bitcoin_mean"] >= 0 and 0 <= row["bitcoin_over_cap_share"] <= 1
    assert row["max_drawdown"] <= 0 and tb.annual_volatility([0.1]) is None
    assert tb.one_book(market, monthly, _by_index, (date(2021, 7, 1), date(2021, 9, 30))) == {"skipped": "ranked at too few decisions"}


def test_the_held_share_is_the_target_over_sigma_cut_at_the_fourth_decimal_and_never_above_one():
    assert tb.held_share(0.20) == 0.75
    assert tb.held_share(0.2345) == 0.6396, "0.63965... is cut, not rounded"
    assert tb.held_share(0.15) == 1.0 and tb.held_share(0.10) == 1.0, "a quiet book is not scaled up"


def _books(*, vol_week: float = 0.30, vol_fixed: float = 0.20, count: int = 300):
    books = {}
    for kind, vol in (("week", vol_week), ("fixed", vol_fixed)):
        for k in range(count):
            books[f"t10b_{kind}_{k:03d}"] = {
                "annual_volatility": vol + k / 100_000, "volatility_by_year": {"2021": vol * 2, "2022": vol / 2},
                "annual_sharpe": k / 300, "cost_pct": 40.0 if kind == "week" else 10.0, "max_drawdown": -0.5 if kind == "week" else -0.35,
                "stood_share": 1.0, "hedge_mean": 0.1, "hedge_max": 0.4, "bitcoin_mean": 0.3, "bitcoin_over_cap_share": 0.2}
    return {"measured_at": "2026-11-30T13:00:00Z", "books": books}


_COUNTS = {"members_differ": [], "months_with_ten": 56, "standing": {"passes": True}}
_CHECK = {"differ": [], "rebuilt": 10, "null_measured_at": "2026-11-30T13:00:00Z"}


def test_the_summary_freezes_one_value_from_the_pooled_median_and_reports_the_rest():
    out = tb.summary(_COUNTS, _books(), _CHECK)
    assert out["doors_pass"] and out["books"] == 600
    assert out["sigma"] == pytest.approx((0.20 + 299 / 100_000 + 0.30) / 2), "the pooled median sits between the halves"
    assert out["held_share"] == tb.held_share(out["sigma"]) == 0.5964
    facts = out["facts"]
    assert facts["by_kind"]["week"]["annual_volatility"] == pytest.approx(0.3015, abs=1e-4)
    assert facts["by_kind"]["fixed"]["annual_volatility"] == pytest.approx(0.2015, abs=1e-4), "the halves are reported apart"
    assert facts["by_kind"]["week"]["cost_pct"] == 40.0 and facts["by_kind"]["fixed"]["cost_pct"] == 10.0
    assert facts["past_drawdown_line"] == 600 and facts["by_kind"]["fixed"]["past_drawdown_line_at_held_share"] == 0
    assert facts["by_kind"]["week"]["past_drawdown_line_at_held_share"] == 0, "-0.5 x 0.5964 is short of the line"
    assert set(facts["volatility_by_year"]) == {"2021", "2022"} and facts["sharpe"]["max"] == pytest.approx(299 / 300)
    assert tb.summary(_COUNTS, _books(vol_week=0.10, vol_fixed=0.10), _CHECK)["held_share"] == 1.0


def test_no_value_is_given_when_a_door_does_not_pass():
    for counts, null, check, door in (
            ({**_COUNTS, "members_differ": ["2021-10-01"]}, _books(), _CHECK, "universe"),
            ({**_COUNTS, "standing": {"passes": False}}, _books(), _CHECK, "stands"),
            (_COUNTS, _books(count=299), _CHECK, "complete"),
            (_COUNTS, _books(), {**_CHECK, "differ": ["t10b_week_000"]}, "rebuilt"),
            (_COUNTS, _books(), {**_CHECK, "null_measured_at": "another run"}, "rebuilt")):
        out = tb.summary(counts, null, check)
        assert out == {"doors": out["doors"], "doors_pass": False} and out["doors"][door] is False, door
    assert "sigma" not in tb.summary({}, {}, {})


def test_the_null_is_this_measurements_own_and_the_check_rebuilds_ten(monkeypatch):
    variables = tb.null_variables()
    assert len(variables) == 600 and sum(n.startswith("t10b_week_") for n in variables) == 300
    market, names = _world()
    assert variables["t10b_fixed_000"](market, names[1], SUNDAY) != td.null_variables()["t10_fixed_000"](market, names[1], SUNDAY)
    built = []

    def fake(market_, monthly, read, span=tb.SPAN):
        built.append(read)
        return {"annual_volatility": 0.2}

    monkeypatch.setattr(tb, "one_book", fake)
    wanted = [f"t10b_{kind}_{k:03d}" for kind in tb.KINDS for k in range(tb.NULL_CHECK)]
    assert tb.null_check(None, {}, {n: {"annual_volatility": 0.2} for n in wanted}) == [] and len(built) == 10
    assert tb.null_check(None, {}, {n: {"annual_volatility": 0.3 if n == wanted[7] else 0.2} for n in wanted}) == [wanted[7]]


def test_the_commands_refuse_what_they_cannot_read(monkeypatch, capsys, tmp_path):
    for command in ("counts", "null", "check", "summary"):
        assert tb.main([command]) == tb.EXIT_USAGE, command
    assert tb.main(["counts", "--members", str(tmp_path / "missing.json")]) == tb.EXIT_USAGE
    stopped = tmp_path / "counts.json"
    stopped.write_text(json.dumps({"members_differ": [], "standing": {"passes": False}}), encoding="utf-8")
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    assert tb.main(["null", "--counts", str(stopped)]) == tb.EXIT_USAGE, "host: never"
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(tb.lab, "hold", lambda *a, **k: pytest.fail("no market is loaded for a refused command"))
    assert tb.main(["null", "--counts", str(stopped)]) == tb.EXIT_USAGE, "the book does not stand: no null"
    thin = tmp_path / "null.json"
    thin.write_text(json.dumps({"books": {"t10b_week_000": {}}}), encoding="utf-8")
    assert tb.main(["check", "--null", str(thin)]) == tb.EXIT_USAGE, "not the six hundred"
    assert "refused" in capsys.readouterr().err


def test_the_four_commands_run_end_to_end_and_each_output_feeds_the_next(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    names = [f"t10b_{kind}_{k:03d}" for kind in tb.KINDS for k in range(6)]
    small = {n: sl.lab._control(n.split("_")[1], 9500 + int(n[-3:])) for n in names}
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(tb.lab, "hold", lambda cache, attach=False: market)
    monkeypatch.setattr(tb, "STAND_YEARS", (2021, 2022))
    monkeypatch.setattr(tb, "NULLS", len(names))
    monkeypatch.setattr(tb, "null_variables", lambda count=None: small)

    def run(*argv, to):
        code = tb.main(list(argv))
        out = capsys.readouterr().out
        (tmp_path / to).write_text(out, encoding="utf-8")
        return code, json.loads(out)

    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    code, counts = run("counts", "--members", str(members), to="counts.json")
    assert code == tb.EXIT_OK and counts["members_differ"] == [] and counts["standing"]["passes"]
    code, null = run("null", "--counts", str(tmp_path / "counts.json"), to="null.json")
    assert code == tb.EXIT_OK and set(null["books"]) == set(names)
    assert all(len(b["monthly_net"]) == 60 and b["annual_volatility"] > 0 for b in null["books"].values()), "the span's sixty months"
    code, check = run("check", "--null", str(tmp_path / "null.json"), to="check.json")
    assert code == tb.EXIT_OK and check["differ"] == [] and check["null_measured_at"] == null["measured_at"]
    code, out = run("summary", "--counts", str(tmp_path / "counts.json"), "--null", str(tmp_path / "null.json"),
                    "--check", str(tmp_path / "check.json"), to="summary.json")
    assert code == tb.EXIT_OK and out["doors_pass"] and 0 < out["held_share"] <= 1.0
    assert out["sigma"] == statistics.median(b["annual_volatility"] for b in null["books"].values())
    assert set(out["facts"]["by_kind"]) == set(tb.KINDS) and "2021" in out["facts"]["volatility_by_year"]
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    code, stopped = run("counts", "--members", str(moved), to="stopped.json")
    assert code == tb.EXIT_BLOCKED and "standing" not in stopped, "another universe: nothing is counted"
    code, refused = run("summary", "--counts", str(tmp_path / "stopped.json"), "--null", str(tmp_path / "null.json"),
                        "--check", str(tmp_path / "check.json"), to="refused.json")
    assert code == tb.EXIT_BLOCKED and "sigma" not in refused and "facts" not in refused, "a door stopped: no value leaves"
