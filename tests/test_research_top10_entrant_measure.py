"""The entrant book's one return read, both sides, beside fake-entrant books (STRATEGY_DISCOVERY_LOOP_V0.1 s. 304)."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import strategy_ladder as sl
from scripts.research import top10_door as td
from scripts.research import top10_entrant_doors as ed
from scripts.research import top10_entrant_measure as em
from scripts.research import top10_ladder as lad
from scripts.research import top10_pair as tp

WORLD_SPAN = (date(2021, 7, 1), date(2022, 6, 30))


def _stamp(day: date) -> int:
    return int((day - date(1970, 1, 1)).total_seconds() * 1000) + 3600 * 1000


def _world(*, coins: int = 12):
    """Bitcoin and ``coins`` others from 2021-01 with what the command's market holds; volumes swing on cycles of
    their own, so the first ten change from month to month."""
    start, end = date(2021, 1, 1), date(2022, 7, 8)
    days = [start + timedelta(days=k) for k in range((end - start).days + 1)]
    names = ["BTCUSDT"] + [f"C{i:02d}USDT" for i in range(coins)]
    bars, flow, funding = {}, {}, {}
    for i, symbol in enumerate(names):
        price = 100.0
        bars[symbol], flow[symbol], funding[symbol] = {}, {}, []
        for k, day in enumerate(days):
            move = 0.01 * math.sin(k / (3 + i)) + 0.004 * math.cos(k * (i + 1) / 7)
            volume = 1e9 * (1 + 0.6 * math.sin(k / (9 + 2 * i) + i))
            bars[symbol][day] = xsb.Bar(open=price, close=price * (1 + move), quote_volume=volume,
                                        high=price * 1.02, low=price * 0.98)
            flow[symbol][day] = (0.5, 1000.0 * (1 + 0.3 * math.sin(k / (11 + i))))
            funding[symbol].append((_stamp(day), 0.0001 * (1 + math.sin(k / (5 + i)))))
            price *= 1 + move
    market = xsb.Market(bars=bars, funding=funding)
    market.trade_flow = flow
    return market, names


def _members(tmp_path, market):
    path = tmp_path / "members.json"
    path.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    return path


def test_the_registered_lines():
    assert em.SPEC == "TOP10_ENTRANT_MEASURE_V0.1" and em.SPAN == sl.SPAN and em.SPAN[1] == date(2024, 12, 31)
    assert em.SIDES == {"buy": 1, "sell": -1} and em.CANDIDATES == 2 and em.NULL_BOOKS == 300
    assert lad.HELD_SHARE == 0.6052, "the size is the frozen one (section 301.5)"


def test_a_fake_book_draws_as_many_names_from_the_months_ten_as_the_month_took_in():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    real = ed.month_entrants(monthly)
    assert real and any(real.values())
    first, again, other = em.fake_entries(monthly, 0), em.fake_entries(monthly, 0), em.fake_entries(monthly, 1)
    assert first == again, "book k's draw is fixed"
    assert set(first) == set(real) and all(len(first[m]) == len(real[m]) for m in real)
    assert all(first[m] <= set(monthly[m]) for m in real)
    assert any(first[m] != other[m] for m in real if real[m]), "books differ"


def test_the_sell_side_is_the_buy_side_with_every_sign_turned_and_the_log_has_what_the_sheet_reads():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    entry = ed.month_entrants(monthly)
    log: list = []
    buy, sell = em.weigher_for(entry, 1, log), em.weigher_for(entry, -1)
    days = [(d, m) for d, m in tp.decisions(monthly, WORLD_SPAN)]
    stood = 0
    for day, members in days:
        b, s = buy(market, members, day, "w"), sell(market, members, day, "w")
        assert s == {k: -v for k, v in b.items()}
        stood += bool(b)
    assert stood >= 1
    parts = [p for _, p in log if p]
    assert all({"names", "held", "hedge", "bitcoin", "entrants", "stayers"} <= set(p) for p in parts)
    assert all(p["held"] == p["entrants"] + p["stayers"] for p in parts)


def test_the_measured_book_is_the_doors_book_week_by_week():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    entry = ed.month_entrants(monthly)
    for sign in (1, -1):
        run = em.simulated(market, monthly, entry, sign, WORLD_SPAN)
        assert em.same_weeks(run["log"], ed.standing(market, monthly, WORLD_SPAN)), "the engine's weeks are the doors'"
        assert sum(1 for _, p in run["log"] if p) >= 1
    targets: dict = {}
    weigher = em.weigher_for(entry, 1, targets=targets)
    for day, members in tp.decisions(monthly, WORLD_SPAN):
        weigher(market, members, day, "w")
        assert targets[day] == ed.week(market, members, day, entry.get(ed._month(day)), offset=True)[0]
    shifted = [(d, p) for d, p in em.simulated(market, monthly, entry, 1, WORLD_SPAN)["log"]]
    shifted[0] = (shifted[0][0], {**(shifted[0][1] or {"entrants": 0}), "entrants": 99})
    assert not em.same_weeks(shifted, ed.standing(market, monthly, WORLD_SPAN)), "a different week is caught"


def test_a_side_is_judged_beside_its_own_fake_books_with_two_candidates():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    nulls = em.null_books(market, monthly, 1, WORLD_SPAN, count=3)
    assert len(nulls) == 3 and all(set(b) == {"annual_sharpe", "cost_pct", "funding_pct", "max_drawdown", "monthly_net"}
                                   for b in nulls.values())
    out = em.measure_side(market, monthly, "buy", nulls, WORLD_SPAN)
    assert out["ladder"]["rungs"]["2c_beside_null"]["alpha"] == 0.025 and out["ladder"]["held_share"] == 0.6052
    assert out["outcome"] == "CLOSED" and "2b_later_years" in out["closed_by"], "the toy world has no 2023 or 2024"
    own = em.simulated(market, monthly, ed.month_entrants(monthly), 1, WORLD_SPAN)
    assert out["ladder"] == lad.verdict(own["daily"], [b["annual_sharpe"] for b in nulls.values()], WORLD_SPAN, candidates=2)
    assert out["price_leg_described"] == tp.price_carries(own["daily"], WORLD_SPAN)["price_annual_pct"]
    assert out["closed_by"] == out["ladder"]["missed"], "the ladder alone judges (section 301.6)"
    assert out["ledger"] == em.ledger_line(own["daily"], WORLD_SPAN) and out["ledger"]["months"] == 12
    assert out["ledger"]["standard_error_pct"] > 0
    assert "refused" not in out["sheet"] and lad.legs_hold(own["daily"], own["legs_daily"])["holds"]
    sold = em.simulated(market, monthly, ed.month_entrants(monthly), -1, WORLD_SPAN)
    assert lad.report(sold["daily"], WORLD_SPAN)["annual_sharpe"] != lad.report(own["daily"], WORLD_SPAN)["annual_sharpe"]


def test_the_round_reads_both_sides_and_a_fake_book_without_a_sharpe_is_not_a_result(monkeypatch):
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    out = em.measure(market, monthly, WORLD_SPAN, count=2)
    assert set(out["sides"]) == {"buy", "sell"} and out["null_books_per_side"] == 2 and out["candidates_this_round"] == 2
    assert out["outcome"] == ("PASS" if out["passed_sides"] else "CLOSED") and out["reads_returns"] is True
    assert set(out["nulls"]["buy"]) == set(out["nulls"]["sell"]) == {"fake_000", "fake_001"}
    assert all(set(out["sides"][s]["rows"]) == {"daily", "legs_daily", "log"} for s in em.SIDES), "no second simulation later"
    monkeypatch.setattr(em, "same_weeks", lambda log, standing: False)
    with pytest.raises(ValueError):
        em.measure(market, monthly, WORLD_SPAN, count=1)
    monkeypatch.setattr(em, "null_record", lambda daily, span: {"annual_sharpe": None})
    with pytest.raises(ValueError):
        em.null_books(market, monthly, 1, WORLD_SPAN, count=1)


def test_the_command_refuses_what_it_cannot_read(monkeypatch, capsys, tmp_path):
    assert em.main(["measure"]) == em.EXIT_USAGE
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {}}), encoding="utf-8")
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    monkeypatch.setattr(em.lab, "hold", lambda *a, **k: pytest.fail("no market is loaded on the host"))
    assert em.main(["measure", "--members", str(members)]) == em.EXIT_USAGE, "host: never"
    market, _ = _world()
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(em.lab, "hold", lambda cache, **k: market)
    monkeypatch.setattr(em, "measure", lambda *a, **k: pytest.fail("nothing is read in another universe"))
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    assert em.main(["measure", "--members", str(moved), "--cache", str(tmp_path)]) == em.EXIT_BLOCKED
    capsys.readouterr()
    monkeypatch.setattr(em, "measure", lambda *a, **k: (_ for _ in ()).throw(ValueError("fake book 7 has no annual Sharpe")))
    assert em.main(["measure", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)]) == em.EXIT_BLOCKED
    said = capsys.readouterr()
    assert said.out == "" and "fake book 7" in said.err, "not a result: nothing printed"


def test_the_command_runs_end_to_end_with_the_doors_load(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    asked = {}

    def hold(cache, **kwargs):
        asked.update(cache=cache, **kwargs)
        return market

    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(em.lab, "hold", hold)
    monkeypatch.setattr(em, "NULL_BOOKS", 2)
    code = em.main(["measure", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
    said = capsys.readouterr()
    assert code == em.EXIT_OK, said.err
    out = json.loads(said.out)
    assert asked == {"cache": tmp_path, "attach": False, "flow": True} and out["last_day_read"] == "2022-07-08"
    assert out["spec"] == em.SPEC and out["command"] == "measure" and out["null_books_per_side"] == 2
    assert set(out["sides"]) == {"buy", "sell"}
