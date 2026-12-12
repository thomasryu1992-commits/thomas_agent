"""The entrant book's three doors on the top ten, inputs only (STRATEGY_DISCOVERY_LOOP_V0.1 sections 301 - 302)."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import signal_lab as lab
from scripts.research import strategy_ladder as sl
from scripts.research import top10_book as tb
from scripts.research import top10_door as td
from scripts.research import top10_entrant_doors as ed
from scripts.research import top10_pair as tp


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
            flow[symbol][day] = (0.5, 1000.0 * (1 + 0.3 * math.sin(k / (11 + i))))   # trade size moves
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


def _a_standing_week(market):
    monthly = td.monthly_top10(market)
    entry = ed.month_entrants(monthly)
    for day, members in tp.decisions(monthly):
        weights, parts = ed.week(market, members, day, entry.get(date(day.year, day.month, 1)), offset=True)
        if parts:
            return day, members, entry[date(day.year, day.month, 1)], weights, parts
    pytest.fail("the toy world has no standing week")


def test_the_registered_lines_are_the_frames():
    assert ed.SPEC == "TOP10_ENTRANT_DOORS_V0.1" and ed.SPAN == sl.SPAN and ed.SPAN[1] == date(2024, 12, 31)
    assert ed.NEAREST == ("volume_growth_30", "trade_size_growth_30") and ed.STRUCK == tp.STRUCK == 9
    listed = ed.beside()
    assert len(listed) == 11 and listed[-2:] == ed.NEAREST and "listing_age" not in listed
    assert set(listed[:9]) == {name for (tier, name) in lab.SPREAD_NO_BOOK if tier == "*"}
    assert all(name in lab.variables() for name in listed)
    assert (tb.STAND_SHARE, tp.COVER_SHARE, tp.OVERLAP_MAX, tb.MIN_NAMES) == (0.80, 0.90, 0.5, 6)
    assert ed.DOORS == ("standing", "coverage", "overlap")


def test_entrants_are_the_names_not_in_the_month_before_and_a_month_after_a_gap_has_none():
    monthly = {date(2021, 1, 1): list("ABCDEFGHIJ"), date(2021, 2, 1): list("ABCDEFGHKL"),
               date(2021, 4, 1): list("ABCDEFGHKM")}
    entry = ed.month_entrants(monthly)
    assert entry == {date(2021, 2, 1): frozenset("KL")}, "January has no month before; April follows a gap"


def test_a_week_holds_entrants_against_stayers_one_a_side_and_offsets_beta():
    market, _ = _world()
    day, members, entrants, weights, parts = _a_standing_week(market)
    longs = {s: w for s, w in weights.items() if w > 0 and s != sl.HEDGE}
    shorts = {s: w for s, w in weights.items() if w < 0 and s != sl.HEDGE}
    assert set(longs) <= entrants and not (set(shorts) & entrants)
    assert parts["entrants"] >= 1 and parts["stayers"] >= 1 and parts["names"] >= tb.MIN_NAMES
    bare, _ = ed.week(market, members, day, entrants, offset=False)
    assert math.isclose(sum(w for w in bare.values() if w > 0), 1.0) and math.isclose(sum(w for w in bare.values() if w < 0), -1.0)
    _, vols, betas = tp.rankable(market, members, day, [])
    assert math.isclose(sum(w * betas[s] for s, w in weights.items()), 0.0, abs_tol=1e-9), "Bitcoin carries the offset"
    assert set(bare) == set(longs) | set(shorts) | ({sl.HEDGE} & set(bare))


def test_a_side_of_one_name_is_the_whole_side_and_ties_never_seat_a_stayer_by_spelling():
    market, _ = _world()
    day, members, entrants, _, _ = _a_standing_week(market)
    rows, _, _ = tp.rankable(market, members, day, [])
    one = frozenset([sorted(rows)[-1]])
    bare, parts = ed.week(market, members, day, one, offset=False)
    assert bare[sorted(rows)[-1]] == 1.0 and parts["entrants"] == 1
    assert sum(1 for w in bare.values() if w > 0) == 1, "no stayer joins the entrant's side"


def test_a_week_is_flat_without_an_entry_a_side_or_enough_names():
    market, _ = _world()
    day, members, entrants, _, _ = _a_standing_week(market)
    assert ed.week(market, members, day, None, offset=True) == ({}, {})
    assert ed.week(market, members, day, frozenset(), offset=True) == ({}, {})
    assert ed.week(market, members, day, frozenset(members), offset=True) == ({}, {}), "no stayer"
    assert ed.week(market, members[:5], day, frozenset(members[:1]), offset=True) == ({}, {}), "under six names"


def test_the_doors_run_on_inputs_only_and_name_the_first_closed(monkeypatch):
    market, _ = _world()

    def never(*args, **kwargs):
        raise AssertionError("a return was read")

    for name in ("measure", "simulate_held", "decision_ics"):
        monkeypatch.setattr(sl, name, never)
    monkeypatch.setattr(xsb, "simulate", never)
    monkeypatch.setattr(tb, "one_book", never)
    for name in ("simulated", "measure_p2"):
        monkeypatch.setattr(tp, name, never)
    out = ed.doors(market, td.monthly_top10(market))
    assert out["reads_returns"] is False and out["outcome"] in ("PASS", "CLOSED")
    assert out["closed_at"] == next((d for d in ed.DOORS if not out[d]["passes"]), None)
    assert set(out["overlap"]["beside"]) == set(ed.beside())
    assert out["standing"]["passes"] is False, "the toy world ends in 2022: 2023 and 2024 never stand"
    assert out["coverage"]["passes"] is False, "a year of the span without a cell does not pass"
    assert out["overlap"]["decisions_with_a_book"] >= 1


def test_the_command_refuses_what_it_cannot_read(monkeypatch, capsys, tmp_path):
    assert ed.main(["doors"]) == ed.EXIT_USAGE
    assert ed.main(["doors", "--members", str(tmp_path / "missing.json")]) == ed.EXIT_USAGE
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {}}), encoding="utf-8")
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    monkeypatch.setattr(ed.lab, "hold", lambda *a, **k: pytest.fail("no market is loaded on the host"))
    assert ed.main(["doors", "--members", str(members)]) == ed.EXIT_USAGE, "host: never"
    assert "refused" in capsys.readouterr().err
    market, _ = _world()
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(ed.lab, "hold", lambda cache, **k: None)
    assert ed.main(["doors", "--members", str(members), "--cache", str(tmp_path)]) == ed.EXIT_BLOCKED
    assert capsys.readouterr().out == ""
    monkeypatch.setattr(ed.lab, "hold", lambda cache, **k: market)
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    assert ed.main(["doors", "--members", str(moved), "--cache", str(tmp_path)]) == ed.EXIT_BLOCKED, "another universe"
    captured = capsys.readouterr()
    assert captured.out == "" and "not the recorded one" in captured.err


def test_a_series_that_never_answers_blocks_and_a_whole_world_runs_end_to_end(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    monthly = td.monthly_top10(market)
    asked = {}

    def hold(cache, **kwargs):
        asked.update(cache=cache, **kwargs)
        return market

    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(ed.lab, "hold", hold)
    assert ed.without_values(market, monthly) == [], "the toy world feeds every listed series"
    silent = dict(lab.variables())
    silent["volume_growth_30"] = ("price_volume", lambda m, s, d: None)
    with monkeypatch.context() as patch:
        patch.setattr(ed.lab, "variables", lambda: silent)
        code = ed.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
        said = capsys.readouterr()
    assert code == ed.EXIT_BLOCKED and said.out == "" and "volume_growth_30" in said.err
    code = ed.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    assert asked == {"cache": tmp_path, "attach": False, "flow": True}, "P2's doors' load"
    assert code == ed.EXIT_OK and out["spec"] == ed.SPEC and out["command"] == "doors" and out["reads_returns"] is False
    assert out["last_day_read"] == "2022-07-08" and out["book"]["long"] == "entrants"
    direct = ed.doors(market, monthly)
    assert {k: out[k] for k in ("standing", "coverage", "overlap", "outcome")} == \
        {k: direct[k] for k in ("standing", "coverage", "overlap", "outcome")}
