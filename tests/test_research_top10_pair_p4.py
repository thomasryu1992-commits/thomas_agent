"""P4's input-only doors on the top-10 book (STRATEGY_DISCOVERY_LOOP_V0.1 section 266)."""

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
from scripts.research import top10_pair_p1 as p1
from scripts.research import top10_pair_p4 as p4

WORLD_SPAN = (date(2021, 7, 1), date(2022, 6, 30))


def _stamp(day: date) -> int:
    return int((day - date(1970, 1, 1)).total_seconds() * 1000) + 3600 * 1000


def _world(*, coins: int = 12):
    """Bitcoin and ``coins`` others from 2021-01 with everything P4's run attaches: the perp's trade flow and
    funding, a spot pair of the same name with its own flow, and the premium index. Every series moves on a cycle
    of its own, so each variable orders the coins differently week by week."""
    start, end = date(2021, 1, 1), date(2022, 7, 8)
    days = [start + timedelta(days=k) for k in range((end - start).days + 1)]
    names = ["BTCUSDT"] + [f"C{i:02d}USDT" for i in range(coins)]
    bars, flow, spot, spot_flow, funding, premium = {}, {}, {}, {}, {}, {}
    for i, symbol in enumerate(names):
        price = 100.0
        bars[symbol], flow[symbol], spot[symbol], spot_flow[symbol], premium[symbol] = {}, {}, {}, {}, {}
        funding[symbol] = []
        for k, day in enumerate(days):
            move = 0.01 * math.sin(k / (3 + i)) + 0.004 * math.cos(k * (i + 1) / 7)
            volume = (1e9 - i * 1e6) * (1 + 0.3 * math.sin(k / (17 + 2 * i)))
            bars[symbol][day] = xsb.Bar(open=price, close=price * (1 + move), quote_volume=volume,
                                        high=price * 1.02, low=price * 0.98)
            flow[symbol][day] = (0.5 + 0.1 * math.sin(k / (13 + i)), 1000.0 * (1 + 0.3 * math.cos(k / (11 + 3 * i))))
            spot[symbol][day] = xsb.Bar(open=price, close=price * (1 + move),
                                        quote_volume=volume * (0.3 + 0.1 * math.cos(k / (19 + i))))
            spot_flow[symbol][day] = (0.5 + 0.1 * math.cos(k / (9 + 2 * i)), 500.0 * (1 + 0.2 * math.sin(k / (7 + i))))
            funding[symbol].append((_stamp(day), 0.0001 * math.sin(k / (25 + 2 * i))))
            premium[symbol][day] = 0.0005 * math.cos(k / (29 + i))
            price *= 1 + move
    market = xsb.Market(bars=bars, funding=funding)
    market.trade_flow, market.spot, market.spot_flow, market.premium = flow, spot, spot_flow, premium
    market.spot_of = {s: (s, 1.0) for s in names}
    return market, names


def _reads():
    registry = sl.lab.variables()
    return [registry[name][1] for name, _way in p4.LEGS]


def _members(tmp_path, market):
    path = tmp_path / "members.json"
    path.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    return path


def test_the_registered_values_are_p4s_and_the_lines_p1_and_p2_are_untouched():
    assert p4.LEGS == (("trade_size_30", 1), ("funding_30", -1)) and p4.LONG_HIGH is True
    assert (p4.COVER_SHARE, p4.OVERLAP_MAX, p4.MIN_COMPARED, p4.STRUCK) == (0.90, 0.5, 20, 9), "the frame's lines"
    assert (p4.COVER_SHARE, p4.OVERLAP_MAX, p4.MIN_COMPARED) == (tp.COVER_SHARE, tp.OVERLAP_MAX, tp.MIN_COMPARED)
    books = p4.listed()
    struck = {name for (tier, name) in sl.lab.SPREAD_NO_BOOK if tier == "*"}
    assert len(struck) == 9 and set(books[:9]) == struck, "the nine struck on every tier, read from the code"
    assert books[9:] == ("trade_size_30", "funding_30", "funding_7", "illiquidity_30", "spot_trade_size_30",
                         "premium_30", "momentum_7", "momentum_30")
    assert len(set(books)) == 17 and set(books) <= set(sl.lab.variables())
    assert p4.SPAN == sl.SPAN == p1.SPAN and p4.SPEC == "TOP10_PAIR_P4_V0.1"
    assert p1.LEGS == (("spot_taker_share_30", 1), ("taker_buy_share_30", -1)) and len(p1.listed()) == 17
    assert tp.LEGS == (("volume_growth_30", 1), ("trade_size_growth_30", -1)) and tp.LONG_HIGH is False


def test_a_changed_strike_list_stops_the_run(monkeypatch):
    monkeypatch.setattr(sl.lab, "SPREAD_NO_BOOK", {**sl.lab.SPREAD_NO_BOOK, ("*", "illiquidity_30"): "x"})
    with pytest.raises(ValueError, match="not the registered 9"):
        p4.listed()


def test_the_doors_are_p1s_functions_given_p4s_legs_side_and_list():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    ours = p4.doors(market, monthly, WORLD_SPAN)
    assert ours == p1.doors_of(market, monthly, p4.LEGS, True, p4.listed(), {}, WORLD_SPAN)
    assert ours["score"] == {"legs": [["trade_size_30", 1], ["funding_30", -1]], "long_high": True,
                             "beside": list(p4.listed()), "composites": {}}
    assert ours["reads_returns"] is False and set(ours["overlap"]["beside"]) == set(p4.listed())
    sold = p1.doors_of(market, monthly, p4.LEGS, False, p4.listed(), {}, WORLD_SPAN)["overlap"]["beside"]
    assert sold["trade_size_30"]["median"] == -ours["overlap"]["beside"]["trade_size_30"]["median"], "the other side is the mirror"


def test_p4_buys_the_names_with_large_tickets_and_low_funding():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    size, funding = _reads()
    score_of = p1.rank_sum_of(p4.LEGS)
    day, members = next((d, m) for d, m in tp.decisions(monthly, WORLD_SPAN)
                        if tp.week(market, m, d, [size, funding], score_of, long_high=p4.LONG_HIGH, offset=False)[0])
    weights, _ = tp.week(market, members, day, [size, funding], score_of, long_high=p4.LONG_HIGH, offset=False)
    rows, _, _ = tp.rankable(market, members, day, [size, funding])
    score = score_of(rows)
    best, worst = max(score, key=lambda s: (score[s], s)), min(score, key=lambda s: (score[s], s))
    assert weights[best] > 0 > weights[worst], "the high side of the score is bought"
    by_hand = {"A": [5.0, 0.3], "B": [9.0, 0.1], "C": [1.0, 0.2]}
    assert score_of(by_hand) == {"A": 2 + 1, "B": 3 + 3, "C": 1 + 2}, "a large ticket ranks high, a high funding ranks low"
    beside = p4.doors(market, monthly, WORLD_SPAN)["overlap"]["beside"]
    assert beside["trade_size_30"]["median"] > 0 > beside["funding_30"]["median"], "each leg on its side"
    assert all(v["decisions"] >= 20 for v in beside.values())


def test_the_premium_attached_is_the_registered_readers_for_the_named_coins_cut_at_the_end(monkeypatch, tmp_path):
    market, names = _world(coins=4)
    whole = market.premium
    market.premium = {}
    asked = {}

    def read(cache, symbols, last):
        asked.update(cache=cache, symbols=list(symbols), last=last)
        return {s: {d: v for d, v in whole[s].items() if d <= last} for s in symbols if s in whole}

    monkeypatch.setattr(p4.lab, "read_premium", read)
    end = date(2021, 12, 31)
    got = p4.attach_premium(market, tmp_path, [names[2], names[0], names[2], "GONEUSDT"], end)
    assert asked == {"cache": tmp_path, "symbols": sorted({names[0], names[2], "GONEUSDT"}), "last": end}
    assert set(got.premium) == {names[0], names[2]} and max(got.premium[names[0]]) == end
    reader = sl.lab.variables()["premium_30"][1]
    assert reader(got, names[2], date(2021, 11, 7)) is not None and reader(got, names[1], date(2021, 11, 7)) is None


def test_the_last_day_sees_the_spot_flow_and_the_premium_and_a_market_past_the_span_is_refused(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    assert p4.last_day(market) == sl.lab.last_day(market) == date(2022, 7, 8)
    market.spot_flow["BTCUSDT"][date(2022, 9, 1)] = (0.5, 1.0)
    assert sl.lab.last_day(market) == date(2022, 7, 8) and p4.last_day(market) == date(2022, 9, 1)
    del market.spot_flow["BTCUSDT"][date(2022, 9, 1)]
    late = dict(market.premium)
    late["BTCUSDT"] = {**late["BTCUSDT"], date(2022, 10, 1): 0.0}
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(p4.lab, "hold_spot_flow", lambda cache, span: market)
    monkeypatch.setattr(p4.lab, "read_premium", lambda cache, symbols, last: late)
    monkeypatch.setattr(p4, "SPAN", (date(2020, 1, 1), date(2022, 7, 8)))
    monkeypatch.setattr(p4, "doors", lambda *a, **k: pytest.fail("nothing is counted past the span"))
    assert p4.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)]) == p4.EXIT_USAGE
    said = capsys.readouterr()
    assert said.out == "" and "past the search span" in said.err


def test_the_command_refuses_what_it_cannot_read(monkeypatch, capsys, tmp_path):
    assert p4.main(["doors"]) == p4.EXIT_USAGE
    assert p4.main(["doors", "--members", str(tmp_path / "missing.json")]) == p4.EXIT_USAGE
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {}}), encoding="utf-8")
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    monkeypatch.setattr(p4.lab, "hold_spot_flow", lambda *a, **k: pytest.fail("no market is loaded on the host"))
    assert p4.main(["doors", "--members", str(members)]) == p4.EXIT_USAGE, "host: never"
    assert "refused" in capsys.readouterr().err
    market, _ = _world()
    premium = market.premium
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(p4.lab, "read_premium", lambda cache, symbols, last: premium)
    monkeypatch.setattr(p4.lab, "hold_spot_flow", lambda cache, span: None)
    assert p4.main(["doors", "--members", str(members), "--cache", str(tmp_path)]) == p4.EXIT_BLOCKED
    assert capsys.readouterr().out == "", "a piece of the market is missing: not a result"
    monkeypatch.setattr(p4.lab, "hold_spot_flow", lambda cache, span: market)
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    assert p4.main(["doors", "--members", str(moved), "--cache", str(tmp_path)]) == p4.EXIT_BLOCKED, "another universe"
    captured = capsys.readouterr()
    assert captured.out == "" and "not the recorded one" in captured.err


def test_a_series_that_was_not_loaded_blocks_the_run_and_closes_nothing(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(p4, "doors", lambda *a, **k: pytest.fail("nothing is counted on a market without its series"))

    def run(market, premium):
        monkeypatch.setattr(p4.lab, "hold_spot_flow", lambda cache_, span: market)
        monkeypatch.setattr(p4.lab, "read_premium", lambda cache_, symbols, last: premium)
        code = p4.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
        return code, capsys.readouterr()

    whole, _ = _world()
    premium = whole.premium
    code, said = run(_world()[0], {})
    assert code == p4.EXIT_BLOCKED and said.out == "", "no output: the launcher reads this as a run that did not stand"
    assert "premium_30" in said.err and "funding_30" not in said.err and "trade_size_30" not in said.err
    no_flow, _ = _world()
    no_flow.trade_flow = {}
    code, said = run(no_flow, premium)
    assert code == p4.EXIT_BLOCKED and said.out == "" and "trade_size_30" in said.err and "funding_30" not in said.err
    no_funding, _ = _world()
    no_funding.funding = {}
    code, said = run(no_funding, premium)
    assert code == p4.EXIT_BLOCKED and said.out == "" and "funding_30" in said.err and "funding_7" in said.err
    no_spot_flow, _ = _world()
    no_spot_flow.spot_flow = {}
    code, said = run(no_spot_flow, premium)
    assert code == p4.EXIT_BLOCKED and said.out == "" and "spot_trade_size_30" in said.err
    assert p4.without_values(whole, td.monthly_top10(whole)) == [], "the toy world feeds both legs and every listed book"


def test_the_doors_run_end_to_end_and_read_no_return(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    market.bars["ZZZUSDT"] = {d: xsb.Bar(open=b.open, close=b.close, quote_volume=1.0, high=b.high, low=b.low)
                              for d, b in market.bars["BTCUSDT"].items()}       # never among the ten
    market.funding["ZZZUSDT"] = list(market.funding["BTCUSDT"])
    premium = {**market.premium, "ZZZUSDT": market.premium["BTCUSDT"]}
    market.premium = {}
    asked = {}

    def hold(cache, span):
        asked.update(cache=cache, span=span)
        return market

    def read(cache, symbols, last):
        asked.update(premium=(cache, list(symbols), last))
        return {s: premium[s] for s in symbols}

    def never(*args, **kwargs):
        raise AssertionError("a return was read")

    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(p4.lab, "hold_spot_flow", hold)
    monkeypatch.setattr(p4.lab, "read_premium", read)
    monkeypatch.setattr(p4.lab, "hold", lambda *a, **k: pytest.fail("the spot-flow loader is the one that is called"))
    for name in ("measure", "simulate_held", "decision_ics"):
        monkeypatch.setattr(sl, name, never)
    monkeypatch.setattr(xsb, "simulate", never)
    monkeypatch.setattr(tb, "one_book", never)
    monkeypatch.setattr(tp, "simulated", never)
    monkeypatch.setattr(tp, "measure_p2", never)
    code = p4.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    held = {s for members in td.monthly_top10(market).values() for s in members}
    assert asked == {"cache": tmp_path, "span": sl.SPAN, "premium": (tmp_path, sorted(held), sl.SPAN[1])}
    assert held == set(market.bars) - {"ZZZUSDT"} and set(market.premium) == held, "the universe's coins only"
    assert out["spec"] == "TOP10_PAIR_P4_V0.1" and out["command"] == "doors" and out["reads_returns"] is False
    assert set(out["overlap"]["beside"]) == set(p4.listed()) and out["score"]["long_high"] is True
    assert out["outcome"] == "CLOSED" and code == p4.EXIT_BLOCKED, "the toy world has no 2020, 2023 or 2024"
    assert out["closed_at"] == "standing" and out["coverage"]["passes"] is False
    assert set(out["coverage"]["years"]) == {"2020", "2021", "2022", "2023", "2024"}
    assert out["overlap"]["beside"]["trade_size_30"]["median"] > 0 > out["overlap"]["beside"]["funding_30"]["median"]
    monkeypatch.setattr(p4, "doors", lambda *a, **k: {"outcome": "PASS"})
    assert p4.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)]) == p4.EXIT_OK
