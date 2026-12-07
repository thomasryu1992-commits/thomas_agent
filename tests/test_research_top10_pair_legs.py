"""The thirteen pairs' input-only count on the top-10 book (STRATEGY_DISCOVERY_LOOP_V0.1 section 268)."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import strategy_ladder as sl
from scripts.research import top10_book as tb
from scripts.research import top10_door as td
from scripts.research import top10_pair as tp
from scripts.research import top10_pair_legs as legs
from scripts.research import top10_pair_p1 as p1
from scripts.research import top10_pair_p4 as p4

WORLD_SPAN = (date(2021, 7, 1), date(2022, 6, 30))


def _stamp(day: date) -> int:
    return int((day - date(1970, 1, 1)).total_seconds() * 1000) + 3600 * 1000


def _world(*, coins: int = 12):
    """Bitcoin and ``coins`` others from 2021-01 with everything the count's market holds: the perp's trade flow and
    funding and a spot pair of the same name with its own flow. Every series moves on a cycle of its own."""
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
            volume = (1e9 - i * 1e6) * (1 + 0.3 * math.sin(k / (17 + 2 * i)))
            wide = 0.01 * (2 + math.sin(k / (15 + i)))
            bars[symbol][day] = xsb.Bar(open=price, close=price * (1 + move), quote_volume=volume,
                                        high=price * (1 + wide), low=price * (1 - wide))
            flow[symbol][day] = (0.5 + 0.1 * math.sin(k / (13 + i)), 1000.0 * (1 + 0.3 * math.cos(k / (11 + 3 * i))))
            spot[symbol][day] = xsb.Bar(open=price, close=price * (1 + move),
                                        quote_volume=volume * (0.3 + 0.1 * math.cos(k / (19 + i))))
            spot_flow[symbol][day] = (0.5 + 0.1 * math.cos(k / (9 + 2 * i)), 500.0 * (1 + 0.2 * math.sin(k / (7 + i))))
            funding[symbol].append((_stamp(day), 0.0001 * math.sin(k / (25 + 2 * i))))
            price *= 1 + move
    market = xsb.Market(bars=bars, funding=funding)
    market.trade_flow, market.spot, market.spot_flow = flow, spot, spot_flow
    market.spot_of = {s: (s, 1.0) for s in names}
    return market, names


def _members(tmp_path, market):
    path = tmp_path / "members.json"
    path.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    return path


def _order(names):
    """A reading that ranks the coins by their place in ``names``, the same every day."""
    place = {s: float(i) for i, s in enumerate(names)}
    return lambda market, symbol, day: place.get(symbol)


def test_the_registered_pairs_are_the_thirteen_and_the_lines_are_the_frames():
    assert legs.VARIABLES == ("volume_growth_30", "spread_30", "funding_30", "spot_share_30", "taker_buy_share_30",
                              "spot_taker_share_30")
    assert set(legs.VARIABLES) <= set(sl.lab.variables())
    assert legs.pairs() == (
        ("volume_growth_30", "spread_30"), ("volume_growth_30", "funding_30"),
        ("volume_growth_30", "taker_buy_share_30"), ("volume_growth_30", "spot_taker_share_30"),
        ("spread_30", "funding_30"), ("spread_30", "spot_share_30"), ("spread_30", "taker_buy_share_30"),
        ("spread_30", "spot_taker_share_30"), ("funding_30", "spot_share_30"), ("funding_30", "taker_buy_share_30"),
        ("funding_30", "spot_taker_share_30"), ("spot_share_30", "taker_buy_share_30"),
        ("spot_share_30", "spot_taker_share_30"))
    assert len(legs.pairs()) == 13
    assert {frozenset(p) for p in legs.pairs()}.isdisjoint({frozenset(p) for p in legs.LEFT_OUT}), "P1's pair and P3's reading"
    assert set(p1.LEGS[0][0:1] + p1.LEGS[1][0:1]) == set(legs.LEFT_OUT[0]), "the first pair left out is P1's two legs"
    assert (legs.LINE, legs.COVER_SHARE, legs.MIN_COMPARED, legs.MIN_NAMES) == (0.30, 0.90, 20, 6)
    assert (legs.COVER_SHARE, legs.MIN_COMPARED, legs.MIN_NAMES) == (tp.COVER_SHARE, tp.MIN_COMPARED, tb.MIN_NAMES)
    assert legs.SPAN == sl.SPAN == p1.SPAN and legs.SPEC == "TOP10_PAIR_LEGS_V0.1"
    struck = {name for (tier, name) in sl.lab.SPREAD_NO_BOOK if tier == "*"}
    assert struck.isdisjoint(legs.VARIABLES), "none of the nine struck on every tier is counted"
    assert {"trade_size_30", "illiquidity_30", "spot_trade_size_30", "premium_30", "listing_age", "price_delay_30",
            "volume_peak_share_30"}.isdisjoint(legs.VARIABLES), "the lead, the premium, listing age and the two uncovered"
    assert p4.LEGS == (("trade_size_30", 1), ("funding_30", -1)) and tp.LEGS == (("volume_growth_30", 1), ("trade_size_growth_30", -1))


def test_a_pair_left_out_that_is_not_a_registered_pair_stops_the_run(monkeypatch):
    monkeypatch.setattr(legs, "LEFT_OUT", (("taker_buy_share_30", "trade_size_30"),))
    with pytest.raises(ValueError, match="not a pair of the registered variables"):
        legs.pairs()


def test_a_pairs_number_is_the_leg_correlation_the_doors_print():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    table = legs.count(market, monthly, WORLD_SPAN)["pairs"]
    assert set(table) == {f"{a}|{b}" for a, b in legs.pairs()}
    for a, b in (("spread_30", "funding_30"), ("funding_30", "spot_taker_share_30"), ("volume_growth_30", "taker_buy_share_30")):
        door = p1.doors_of(market, monthly, ((a, 1), (b, -1)), True, (a, b), {}, WORLD_SPAN)["overlap"]
        ours = table[f"{a}|{b}"]
        assert ours["median"] == door["leg_rank_correlation_median"] is not None, "the same weeks, the same names, the same number"
        assert ours["decisions_with_names"] == door["decisions_with_a_book"] >= ours["decisions"] >= 20
        assert ours["counted"] is True and ours["covered"] is True and set(ours["coverage"]) == {"2021", "2022"}
        assert ours["quartiles"][0] <= ours["median"] <= ours["quartiles"][1]


def test_a_planted_pair_lands_on_its_side_of_the_line():
    market, names = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    up, down = _order(names), _order(names[::-1])
    shuffled = _order([names[i] for i in (6, 8, 1, 12, 2, 3, 5, 10, 7, 9, 4, 11, 0)])
    stood, same = legs.correlations(market, monthly, [up, up], WORLD_SPAN)
    assert stood == len(same) >= 20 and all(v == pytest.approx(1.0) for v in same)
    together = legs.read_pair(stood, same, True)
    assert together["median"] == 1.0 and together["reaches"] is True and together["score_with_room"] == legs.TOGETHER
    _, opposite = legs.correlations(market, monthly, [up, down], WORLD_SPAN)
    apart = legs.read_pair(stood, opposite, True)
    assert apart["median"] == -1.0 and apart["reaches"] is True and apart["score_with_room"] == legs.APART
    _, loose = legs.correlations(market, monthly, [up, shuffled], WORLD_SPAN)
    unrelated = legs.read_pair(stood, loose, True)
    assert abs(unrelated["median"]) < legs.LINE and unrelated["reaches"] is False and unrelated["score_with_room"] is None
    assert legs.read_pair(30, [0.30] * 30, True)["reaches"] is True, "the line itself reaches"
    assert legs.read_pair(30, [-0.30] * 30, True)["score_with_room"] == legs.APART
    assert legs.read_pair(30, [0.2999] * 30, True)["reaches"] is False


def test_an_uncovered_or_thin_pair_is_not_counted_whatever_its_number():
    uncovered = legs.read_pair(40, [1.0] * 40, False)
    assert uncovered["counted"] is False and uncovered["reaches"] is None and uncovered["median"] == 1.0
    thin = legs.read_pair(19, [1.0] * 19, True)
    assert thin["counted"] is False and thin["reaches"] is None and thin["score_with_room"] is None
    assert legs.read_pair(0, [], True) == {"decisions_with_names": 0, "decisions": 0, "counted": False, "median": None,
                                           "quartiles": None, "reaches": None, "score_with_room": None}
    market, _ = _world()
    whole = legs.count(market, td.monthly_top10(market))          # the registered span: the toy world has two of its five years
    assert whole["not_counted"] == list(whole["pairs"]) and whole["reaching"] == []
    assert all(row["covered"] is False and row["reaches"] is None for row in whole["pairs"].values())
    no_names = legs.correlations(market, {m: v[:5] for m, v in td.monthly_top10(market, WORLD_SPAN).items()},
                                 [_order(list(market.bars))] * 2, WORLD_SPAN)
    assert no_names == (0, []), "under six names no week is read"


def test_the_command_refuses_what_it_cannot_read(monkeypatch, capsys, tmp_path):
    assert legs.main(["count"]) == legs.EXIT_USAGE
    assert legs.main(["count", "--members", str(tmp_path / "missing.json")]) == legs.EXIT_USAGE
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {}}), encoding="utf-8")
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    monkeypatch.setattr(legs.lab, "hold_spot_flow", lambda *a, **k: pytest.fail("no market is loaded on the host"))
    assert legs.main(["count", "--members", str(members)]) == legs.EXIT_USAGE, "host: never"
    assert "refused" in capsys.readouterr().err
    market, _ = _world()
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(legs.lab, "hold_spot_flow", lambda cache, span: None)
    assert legs.main(["count", "--members", str(members), "--cache", str(tmp_path)]) == legs.EXIT_BLOCKED
    assert capsys.readouterr().out == "", "a piece of the market is missing: not a result"
    monkeypatch.setattr(legs.lab, "hold_spot_flow", lambda cache, span: market)
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    assert legs.main(["count", "--members", str(moved), "--cache", str(tmp_path)]) == legs.EXIT_BLOCKED, "another universe"
    captured = capsys.readouterr()
    assert captured.out == "" and "not the recorded one" in captured.err


def test_a_market_past_the_span_or_without_a_series_counts_nothing(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(legs, "count", lambda *a, **k: pytest.fail("nothing is counted"))

    def run(market):
        monkeypatch.setattr(legs.lab, "hold_spot_flow", lambda cache_, span: market)
        code = legs.main(["count", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
        return code, capsys.readouterr()

    whole, _ = _world()
    assert legs.without_values(whole, td.monthly_top10(whole)) == [], "the toy world feeds all six variables"
    no_funding, _ = _world()
    no_funding.funding = {}
    code, said = run(no_funding)
    assert code == legs.EXIT_BLOCKED and said.out == "" and "funding_30" in said.err and "spread_30" not in said.err
    no_spot_flow, _ = _world()
    no_spot_flow.spot_flow = {}
    code, said = run(no_spot_flow)
    assert code == legs.EXIT_BLOCKED and said.out == "" and "spot_taker_share_30" in said.err
    no_flow, _ = _world()
    no_flow.trade_flow = {}
    code, said = run(no_flow)
    assert code == legs.EXIT_BLOCKED and said.out == "" and "taker_buy_share_30" in said.err
    late, _ = _world()
    late.spot_flow["BTCUSDT"][date(2022, 9, 1)] = (0.5, 1.0)
    monkeypatch.setattr(legs, "SPAN", (date(2020, 1, 1), date(2022, 7, 8)))
    code, said = run(late)
    assert code == legs.EXIT_USAGE and said.out == "" and "past the search span" in said.err


def test_the_count_runs_end_to_end_and_reads_no_return_and_no_weight(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    asked = {}

    def hold(cache, span):
        asked.update(cache=cache, span=span)
        return market

    def never(*args, **kwargs):
        raise AssertionError("a return or a weight was read")

    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(legs.lab, "hold_spot_flow", hold)
    for name in ("measure", "simulate_held", "decision_ics"):
        monkeypatch.setattr(sl, name, never)
    monkeypatch.setattr(xsb, "simulate", never)
    for name in ("one_book", "book_weights"):
        monkeypatch.setattr(tb, name, never)
    for name in ("simulated", "measure_p2", "week"):
        monkeypatch.setattr(tp, name, never)
    monkeypatch.setattr(p1, "doors_of", never)
    code = legs.main(["count", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    assert code == legs.EXIT_OK and asked == {"cache": tmp_path, "span": sl.SPAN}
    assert out["spec"] == "TOP10_PAIR_LEGS_V0.1" and out["command"] == "count" and out["reads_returns"] is False
    assert out["line"] == 0.30 and out["variables"] == list(legs.VARIABLES) and len(out["pairs"]) == 13
    assert out["left_out"] == [list(p) for p in legs.LEFT_OUT] and out["last_day_read"] == "2022-07-08"
    assert sorted(out["not_counted"]) == sorted(out["pairs"]) and out["reaching"] == [], "the toy world has no 2020, 2023 or 2024"
    assert all(set(row["coverage"]) == {"2020", "2021", "2022", "2023", "2024"} for row in out["pairs"].values())
