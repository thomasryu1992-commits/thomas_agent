"""The entrants' seat on volume growth among the top ten, inputs only (STRATEGY_DISCOVERY_LOOP_V0.1 section 272)."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import strategy_ladder as sl
from scripts.research import top10_book as tb
from scripts.research import top10_door as td
from scripts.research import top10_entrants as te
from scripts.research import top10_pair as tp
from scripts.research import top10_pair_p1 as p1

NAMES = [f"N{i:02d}USDT" for i in range(13)]


def _index(month: date) -> int:
    return (month.year - 2020) * 12 + month.month - 12          # 2020-12 is month 0


def _rolling(first: date = date(2020, 12, 1), last: date = date(2024, 12, 1)) -> dict[date, list[str]]:
    """Ten of thirteen names a month, the window moving one name on each month: one entrant a month, the last of
    the list."""
    out, month = {}, first
    while month <= last:
        out[month] = [NAMES[(_index(month) + j) % 13] for j in range(10)]
        month = (month + timedelta(days=32)).replace(day=1)
    return out


def _by_place(sign: float = 1.0, *, missing=lambda symbol, day: False):
    """A reading that orders a month's ten by their place in the list: the entrant is the highest (``sign`` 1) or
    the lowest (``sign`` -1)."""
    def read(market, symbol, day):
        if missing(symbol, day):
            return None
        return sign * float((NAMES.index(symbol) - _index(date(day.year, day.month, 1))) % 13)
    return read


def _stamp(day: date) -> int:
    return int((day - date(1970, 1, 1)).total_seconds() * 1000) + 3600 * 1000


def _world(*, coins: int = 12):
    """Bitcoin and ``coins`` others from 2021-01 with what the command's market holds; volumes swing on cycles of
    their own, so the first ten change from month to month."""
    start, end = date(2021, 1, 1), date(2022, 7, 8)
    days = [start + timedelta(days=k) for k in range((end - start).days + 1)]
    names = ["BTCUSDT"] + [f"C{i:02d}USDT" for i in range(coins)]
    bars, flow, spot, spot_flow, funding = {}, {}, {}, {}, {}
    for i, symbol in enumerate(names):
        price = 100.0
        bars[symbol], flow[symbol], spot[symbol], spot_flow[symbol] = {}, {}, {}, {}
        funding[symbol] = []
        for k, day in enumerate(days):
            move = 0.01 * math.sin(k / (3 + i)) + 0.004 * math.cos(k * (i + 1) / 7)
            volume = 1e9 * (1 + 0.6 * math.sin(k / (9 + 2 * i) + i))
            bars[symbol][day] = xsb.Bar(open=price, close=price * (1 + move), quote_volume=volume,
                                        high=price * 1.02, low=price * 0.98)
            flow[symbol][day] = (0.5, 1000.0)
            spot[symbol][day] = xsb.Bar(open=price, close=price * (1 + move), quote_volume=volume * 0.3)
            spot_flow[symbol][day] = (0.5, 500.0)
            funding[symbol].append((_stamp(day), 0.0001))
            price *= 1 + move
    market = xsb.Market(bars=bars, funding=funding)
    market.trade_flow, market.spot, market.spot_flow = flow, spot, spot_flow
    market.spot_of = {s: (s, 1.0) for s in names}
    return market, names


def _members(tmp_path, market):
    path = tmp_path / "members.json"
    path.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    return path


def test_the_registered_lines_are_the_frames_and_the_variable_is_a03s():
    assert (te.VARIABLE, te.LINE, te.YEARS) == ("volume_growth_30", 0.75, (2021, 2022, 2023, 2024))
    assert te.VARIABLE in sl.lab.variables() and te.SPEC == "TOP10_ENTRANTS_V0.1"
    assert (te.COVER_SHARE, te.MIN_NAMES) == (tp.COVER_SHARE, tb.MIN_NAMES) == (0.90, 6)
    assert te.SPAN == sl.SPAN == p1.SPAN and te.SPAN[1] == date(2024, 12, 31), "the confirm span is never read"
    assert te.RECORDED == {2021: 28, 2022: 46, 2023: 40, 2024: 34} and sum(te.RECORDED.values()) == 148


def test_an_entrant_is_a_name_the_month_before_did_not_have():
    monthly = _rolling()
    found = te.entries(monthly)
    assert [m for m, _ in found] == sorted(m for m in monthly if m.year >= 2021) and len(found) == 48
    assert all(names == (monthly[m][-1],) for m, names in found), "the window moves one name on: the last is new"
    gap = dict(monthly)
    gap[date(2022, 5, 1)] = []                                   # a month with fewer than ten has an empty list
    months = [m for m, _ in te.entries(gap)]
    assert date(2022, 5, 1) not in months and date(2022, 6, 1) not in months and date(2022, 7, 1) in months
    assert te.entries({m: v for m, v in monthly.items() if m != date(2020, 12, 1)})[0][0] == date(2021, 2, 1)
    edge = {date(2024, 11, 1): NAMES[:10], date(2024, 12, 1): NAMES[1:11], date(2025, 1, 1): NAMES[2:12]}
    assert te.entries(edge) == [(date(2024, 12, 1), (NAMES[10],))], "2025 is never an entry year"
    days = te.first_decisions(monthly)
    every = tp.decisions(monthly)
    assert all(days[m] == min(d for d, _ in every if (d.year, d.month) == (m.year, m.month)) for m, _ in found)
    assert all(d.day <= 7 for d in days.values()), "the first weekly decision falls in the month's first week"


def test_the_high_side_is_the_side_the_book_buys():
    values = {s: v for s, v in zip(NAMES[:10], (0.3, -0.1, 0.7, 0.2, 0.2, 1.5, -0.4, 0.0, 0.9, 0.5))}
    for names in (10, 9, 7, 6):
        some = dict(list(values.items())[:names])
        weights, _ = tb.book_weights(some, dict.fromkeys(some, 0.5), dict.fromkeys(some, 0.0), long_high=True)
        bought = {s for s, w in weights.items() if w > 0}
        ours = {s for s in some if te.high_side(*te.seat(some, s))}
        assert ours == bought and len(ours) == names // 2, "a tie is broken by the name, as the book breaks it"
    assert te.seat(values, NAMES[5]) == (10, 10) and te.seat(values, NAMES[6]) == (1, 10)
    assert te.seat(values, "ABSENT") is None, "a name without a value has no seat"
    assert te.seat(dict(list(values.items())[:5]), NAMES[0]) is None, "under six ranked names nobody is seated"
    assert [te.high_side(p, 10) for p in (5, 6)] == [False, True] and [te.high_side(p, 9) for p in (5, 6)] == [False, True]


def test_planted_entrants_land_on_their_side_of_the_line():
    monthly = _rolling()
    top = te.count(None, monthly, read=_by_place(1.0))
    assert top["entrants"] == top["seated"] == top["on_high_side"] == 48 and top["share"] == 1.0
    assert top["counted"] is True and top["high_end"] is True and top["seats_from_the_top"] == {"1": 48}
    assert all(row == {"entrants": 12, "seated": 12, "high_side": 12, "seated_share": 1.0, "covered": True,
                       "high_side_share": 1.0} for row in top["years"].values()) and set(top["years"]) == {"2021", "2022", "2023", "2024"}
    bottom = te.count(None, monthly, read=_by_place(-1.0))
    assert bottom["share"] == 0.0 and bottom["high_end"] is False and bottom["seats_from_the_top"] == {"10": 48}
    assert top["entrants_as_recorded"] is False and top["recorded_entrants"] == {"2021": 28, "2022": 46, "2023": 40, "2024": 34}
    assert top["reads_returns"] is False and top["variable"] == "volume_growth_30"

    def table(high, seated=40):
        years = {y: {"entrants": seated // 4, "seated": seated // 4, "high_side": 0} for y in te.YEARS}
        years[2021]["high_side"] = min(high, seated // 4)
        years[2022]["high_side"] = max(0, min(high - seated // 4, seated // 4))
        years[2023]["high_side"] = max(0, min(high - 2 * (seated // 4), seated // 4))
        years[2024]["high_side"] = max(0, high - 3 * (seated // 4))
        return te.read_table(years, {})

    assert table(30)["share"] == 0.75 and table(30)["high_end"] is True, "the line itself is the high end"
    assert table(29)["share"] == 0.725 and table(29)["high_end"] is False


def test_a_year_with_unseated_entrants_is_not_counted_whatever_the_share():
    monthly = _rolling()
    blind = te.count(None, monthly, read=_by_place(1.0, missing=lambda s, d: d.year == 2023 and d.month <= 2
                                                   and s == monthly[date(d.year, d.month, 1)][-1]))
    assert blind["years"]["2023"] == {"entrants": 12, "seated": 10, "high_side": 10, "seated_share": 0.8333,
                                      "covered": False, "high_side_share": 1.0}
    assert blind["counted"] is False and blind["high_end"] is None and blind["share"] == 1.0
    thin = te.count(None, monthly, read=_by_place(1.0, missing=lambda s, d: d.year == 2024 and NAMES.index(s) % 2 == 0))
    assert thin["years"]["2024"]["seated"] < 12 and thin["counted"] is False and thin["high_end"] is None
    short = {m: v for m, v in monthly.items() if m.year != 2022}
    absent = te.count(None, short, read=_by_place(1.0))
    assert absent["years"]["2022"]["entrants"] == 0 and absent["years"]["2022"]["covered"] is False
    assert absent["counted"] is False and absent["high_end"] is None, "a year without an entrant is not a covered year"


def test_the_command_refuses_what_it_cannot_read(monkeypatch, capsys, tmp_path):
    assert te.main(["count"]) == te.EXIT_USAGE
    assert te.main(["count", "--members", str(tmp_path / "missing.json")]) == te.EXIT_USAGE
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {}}), encoding="utf-8")
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    monkeypatch.setattr(te.lab, "hold_spot_flow", lambda *a, **k: pytest.fail("no market is loaded on the host"))
    assert te.main(["count", "--members", str(members)]) == te.EXIT_USAGE, "host: never"
    assert "refused" in capsys.readouterr().err
    market, _ = _world()
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(te.lab, "hold_spot_flow", lambda cache, span: None)
    assert te.main(["count", "--members", str(members), "--cache", str(tmp_path)]) == te.EXIT_BLOCKED
    assert capsys.readouterr().out == "", "a piece of the market is missing: not a result"
    monkeypatch.setattr(te.lab, "hold_spot_flow", lambda cache, span: market)
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    assert te.main(["count", "--members", str(moved), "--cache", str(tmp_path)]) == te.EXIT_BLOCKED, "another universe"
    captured = capsys.readouterr()
    assert captured.out == "" and "not the recorded one" in captured.err


def test_a_market_past_the_span_or_without_the_series_counts_nothing(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(te, "count", lambda *a, **k: pytest.fail("nothing is counted"))

    def run(market):
        monkeypatch.setattr(te.lab, "hold_spot_flow", lambda cache_, span: market)
        code = te.main(["count", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
        return code, capsys.readouterr()

    whole, _ = _world()
    assert te.without_value(whole, td.monthly_top10(whole)) is False, "the toy world feeds the variable"
    silent = dict(sl.lab.variables())
    silent["volume_growth_30"] = ("price_volume", lambda market, symbol, day: None)
    with monkeypatch.context() as patch:
        patch.setattr(te.lab, "variables", lambda: silent)
        assert te.without_value(whole, td.monthly_top10(whole)) is True
        code, said = run(whole)
    assert code == te.EXIT_BLOCKED and said.out == "" and "volume_growth_30" in said.err, "a variable that never answers"
    late, _ = _world()
    late.spot_flow["BTCUSDT"][date(2022, 9, 1)] = (0.5, 1.0)
    monkeypatch.setattr(te, "SPAN", (date(2020, 1, 1), date(2022, 7, 8)))
    code, said = run(late)
    assert code == te.EXIT_USAGE and said.out == "" and "past the search span" in said.err


def test_the_count_runs_end_to_end_and_reads_no_return_and_no_weight(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    asked = {}

    def hold(cache, span):
        asked.update(cache=cache, span=span)
        return market

    def never(*args, **kwargs):
        raise AssertionError("a return or a weight was read")

    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(te.lab, "hold_spot_flow", hold)
    for name in ("measure", "simulate_held", "decision_ics"):
        monkeypatch.setattr(sl, name, never)
    monkeypatch.setattr(xsb, "simulate", never)
    for name in ("one_book", "book_weights"):
        monkeypatch.setattr(tb, name, never)
    for name in ("simulated", "measure_p2", "week", "rankable"):
        monkeypatch.setattr(tp, name, never)
    monkeypatch.setattr(p1, "doors_of", never)
    code = te.main(["count", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    assert code == te.EXIT_OK and asked == {"cache": tmp_path, "span": sl.SPAN}
    assert out["spec"] == "TOP10_ENTRANTS_V0.1" and out["command"] == "count" and out["reads_returns"] is False
    assert out["line"] == 0.75 and out["variable"] == "volume_growth_30" and out["last_day_read"] == "2022-07-08"
    assert set(out["years"]) == {"2021", "2022", "2023", "2024"} and out["entry_years"] == [2021, 2022, 2023, 2024]
    assert out["years"]["2022"]["entrants"] >= 1 and out["years"]["2022"]["seated"] == out["years"]["2022"]["entrants"]
    assert out["years"]["2023"]["entrants"] == 0, "the toy world ends in 2022"
    assert out["counted"] is False and out["high_end"] is None, "two of the four years have no entrant: not counted"
    assert sum(out["seats_from_the_top"].values()) == out["seated"] >= 1
    direct = te.count(market, td.monthly_top10(market))
    assert {k: out[k] for k in ("years", "entrants", "seated", "on_high_side", "share")} == \
        {k: direct[k] for k in ("years", "entrants", "seated", "on_high_side", "share")}
