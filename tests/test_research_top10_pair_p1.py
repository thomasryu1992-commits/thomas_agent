"""P1's input-only doors on the top-10 book (STRATEGY_DISCOVERY_LOOP_V0.1 section 251)."""

from __future__ import annotations

import json
import math
import statistics
from datetime import date, timedelta

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import metrics_basket_search as ms
from scripts.research import strategy_ladder as sl
from scripts.research import top10_book as tb
from scripts.research import top10_door as td
from scripts.research import top10_pair as tp
from scripts.research import top10_pair_p1 as p1

WORLD_SPAN = (date(2021, 7, 1), date(2022, 6, 30))


def _stamp(day: date) -> int:
    return int((day - date(1970, 1, 1)).total_seconds() * 1000) + 3600 * 1000


def _world(*, coins: int = 12, no_spot: tuple[str, ...] = ()):
    """Bitcoin and ``coins`` others from 2021-01 with everything P1's run attaches: the perp's trade flow, a spot
    pair of the same name at the same price with its own flow, and positioning values. Every series moves on a
    cycle of its own, so each variable orders the coins differently week by week. ``no_spot`` coins have no pair."""
    start, end = date(2021, 1, 1), date(2022, 7, 8)
    days = [start + timedelta(days=k) for k in range((end - start).days + 1)]
    names = ["BTCUSDT"] + [f"C{i:02d}USDT" for i in range(coins)]
    bars, flow, spot, spot_flow, metrics = {}, {}, {}, {}, {}
    for i, symbol in enumerate(names):
        price = 100.0
        bars[symbol], flow[symbol], spot[symbol], spot_flow[symbol], metrics[symbol] = {}, {}, {}, {}, {}
        for k, day in enumerate(days):
            move = 0.01 * math.sin(k / (3 + i)) + 0.004 * math.cos(k * (i + 1) / 7)
            volume = (1e9 - i * 1e6) * (1 + 0.3 * math.sin(k / (17 + 2 * i)))
            bars[symbol][day] = xsb.Bar(open=price, close=price * (1 + move), quote_volume=volume,
                                        high=price * 1.02, low=price * 0.98)
            flow[symbol][day] = (0.5 + 0.1 * math.sin(k / (13 + i)), 1000.0 * (1 + 0.3 * math.cos(k / (11 + 3 * i))))
            spot[symbol][day] = xsb.Bar(open=price, close=price * (1 + move),
                                        quote_volume=volume * (0.3 + 0.1 * math.cos(k / (19 + i))))
            spot_flow[symbol][day] = (0.5 + 0.1 * math.cos(k / (9 + 2 * i)), 500.0 * (1 + 0.2 * math.sin(k / (7 + i))))
            metrics[symbol][day] = {"oi": 1e6 * (1 + 0.2 * math.sin(k / (23 + i))), "ls": 0.5 + 0.1 * math.sin(k / (15 + i)),
                                    "top": 0.5 + 0.1 * math.cos(k / (27 + i)), "taker": 0.5 + 0.1 * math.cos(k / (21 + i))}
            price *= 1 + move
    market = xsb.Market(bars=bars, funding={s: [(_stamp(day), 0.00001) for day in days] for s in names})
    market.trade_flow, market.spot, market.spot_flow, market.metrics = flow, spot, spot_flow, metrics
    market.spot_of = {s: (None if s in no_spot else (s, 1.0)) for s in names}
    return market, names


def _reads(legs=p1.LEGS):
    registry = sl.lab.variables()
    return [registry[name][1] for name, _way in legs]


def _write_positioning(cache, metrics, *, until: date | None = None) -> None:
    for symbol, days in metrics.items():
        path = ms.derived_path(cache, symbol)
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [[day.isoformat(), *[values[c] for c in ms.COLUMNS]] for day, values in sorted(days.items())
                if until is None or day <= until]
        path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def _members(tmp_path, market):
    path = tmp_path / "members.json"
    path.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    return path


def test_the_registered_values_are_p1s_and_the_lines_and_p2_are_untouched():
    assert p1.LEGS == (("spot_taker_share_30", 1), ("taker_buy_share_30", -1)) and p1.LONG_HIGH is True
    assert (p1.COVER_SHARE, p1.OVERLAP_MAX, p1.MIN_COMPARED, p1.STRUCK) == (0.90, 0.5, 20, 9), "the frame's lines"
    assert (p1.COVER_SHARE, p1.OVERLAP_MAX, p1.MIN_COMPARED) == (tp.COVER_SHARE, tp.OVERLAP_MAX, tp.MIN_COMPARED)
    books = p1.listed()
    struck = {name for (tier, name) in sl.lab.SPREAD_NO_BOOK if tier == "*"}
    assert len(struck) == 9 and set(books[:9]) == struck, "the nine struck on every tier, read from the code"
    assert books[9:] == ("spot_taker_share_30", "taker_buy_share_30", "spot_taker_share_change_30",
                         "spot_taker_share_position_30", "spot_share_30", "taker_level_30", "oi_growth_30", "ls_level_30")
    assert len(set(books)) == 17 and set(books) <= set(sl.lab.variables())
    assert dict(p1.COMPOSITES) == {"m04_rank_sum": (("oi_growth_30", 1), ("ls_level_30", 1))}, "M04's own score, by rank"
    assert set(p1.others_of(books, p1.COMPOSITES)) == set(books) | {"m04_rank_sum"}
    assert tp.LEGS == (("volume_growth_30", 1), ("trade_size_growth_30", -1)) and tp.LONG_HIGH is False
    assert tp.NEAREST == ("volume_growth_30", "trade_size_growth_30", "trade_size_30") and len(tp.beside()) == 12


def test_a_changed_strike_list_or_a_name_listed_twice_stops_the_run(monkeypatch):
    with pytest.raises(ValueError, match="listed twice"):
        p1.others_of(["oi_growth_30"], {"oi_growth_30": (("oi_growth_30", 1),)})
    monkeypatch.setattr(sl.lab, "SPREAD_NO_BOOK", {**sl.lab.SPREAD_NO_BOOK, ("*", "illiquidity_30"): "x"})
    with pytest.raises(ValueError, match="not the registered 9"):
        p1.listed()


def test_the_score_adds_one_rank_and_one_reversed_rank_and_a_composite_reads_the_rows_end():
    rows = {"A": [0.1, 5.0], "B": [0.3, 1.0], "C": [0.2, 9.0], "D": [0.2, 9.0]}
    assert p1.rank_sum(rows) == {"A": 1 + 3, "B": 4 + 4, "C": 2 + 2, "D": 3 + 1}, "ties fall to the name, then reverse"
    assert p1.rank_sum(rows) == tp.rank_sum(rows), "the same form as P2's score: a rank and a reversed rank"
    both_up = p1.rank_sum_of((("x", 1), ("y", 1)))
    assert both_up(rows) == {"A": 1 + 2, "B": 4 + 1, "C": 2 + 3, "D": 3 + 4}
    wide = {s: [9.9, 7.7, *row] for s, row in rows.items()}
    assert p1.rank_sum_of(p1.LEGS, last=True)(wide) == p1.rank_sum(rows), "a composite's readings follow the score's own"
    assert p1.rank_sum_of(p1.LEGS)(wide) != p1.rank_sum(rows)


def test_these_doors_given_p2s_score_side_and_list_are_p2s_doors():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    theirs = tp.doors(market, monthly, WORLD_SPAN)
    ours = p1.doors_of(market, monthly, tp.LEGS, tp.LONG_HIGH, tp.beside(), {}, WORLD_SPAN)
    for door in ("standing", "coverage", "overlap"):
        assert ours[door] == theirs[door], door
    assert (ours["outcome"], ours["closed_at"], ours["reads_returns"]) == (theirs["outcome"], theirs["closed_at"], False)
    assert ours["overlap"]["decisions_with_a_book"] > 40 and ours["overlap"]["beside"]["volume_growth_30"]["median"] < 0
    flipped = p1.doors_of(market, monthly, tp.LEGS, True, tp.beside(), {}, WORLD_SPAN)
    assert flipped["overlap"]["beside"]["volume_growth_30"]["median"] == -theirs["overlap"]["beside"]["volume_growth_30"]["median"]


def test_p1_buys_the_names_where_the_spot_buys_and_the_perp_does_not():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    spot, perp = _reads()
    day, members = next((d, m) for d, m in tp.decisions(monthly, WORLD_SPAN)
                        if tp.week(market, m, d, [spot, perp], p1.rank_sum, long_high=p1.LONG_HIGH, offset=False)[0])
    weights, _ = tp.week(market, members, day, [spot, perp], p1.rank_sum, long_high=p1.LONG_HIGH, offset=False)
    rows, _, _ = tp.rankable(market, members, day, [spot, perp])
    score = p1.rank_sum(rows)
    best, worst = max(score, key=lambda s: (score[s], s)), min(score, key=lambda s: (score[s], s))
    assert weights[best] > 0 > weights[worst], "the high side of the score is bought"
    doors = p1.doors(market, monthly, WORLD_SPAN)
    beside = doors["overlap"]["beside"]
    assert beside["spot_taker_share_30"]["median"] > 0 > beside["taker_buy_share_30"]["median"], "each leg on its side"
    assert doors["score"] == {"legs": [["spot_taker_share_30", 1], ["taker_buy_share_30", -1]], "long_high": True,
                              "beside": list(p1.listed()), "composites": {"m04_rank_sum": [["oi_growth_30", 1], ["ls_level_30", 1]]}}
    assert set(beside) == set(p1.listed()) | {"m04_rank_sum"} and all(v["decisions"] >= 20 for v in beside.values())
    assert doors["reads_returns"] is False and -1.0 <= doors["overlap"]["leg_rank_correlation_median"] <= 1.0


def test_a_composite_laid_beside_ranks_the_scores_own_names_by_its_own_legs():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    reads = _reads()
    same = {"itself": (reads, p1.rank_sum_of(p1.LEGS, last=True)), "mirror": (reads, p1.rank_sum_of((("a", -1), ("b", 1)), last=True)),
            "first_leg": ([reads[0]], tp.last_value)}
    out = p1.overlap(market, monthly, reads, p1.rank_sum, True, same, WORLD_SPAN)
    assert out["beside"]["itself"]["median"] == pytest.approx(1.0) and out["beside"]["mirror"]["median"] == pytest.approx(-1.0)
    assert {"itself", "mirror"} <= set(out["same_book_as"]) and out["passes"] is False
    assert 0 < out["beside"]["first_leg"]["median"] < 1, "a leg's own book leans the score's way and is not the score"
    registry = sl.lab.variables()
    m04 = p1.others_of([], p1.COMPOSITES)["m04_rank_sum"]
    legs = [registry["oi_growth_30"][1], registry["ls_level_30"][1]]
    day, members = tp.decisions(monthly, WORLD_SPAN)[20]
    listed_book, _ = tp.week(market, members, day, [*reads, *m04[0]], m04[1], long_high=True, offset=False)
    by_hand, _ = tp.week(market, members, day, [*reads, *legs], lambda rows: p1.rank_sum_of((("o", 1), ("l", 1)))(
        {s: row[2:] for s, row in rows.items()}), long_high=True, offset=False)
    assert listed_book == by_hand and listed_book, "the sum of the two legs' ranks, on the names the score ranks"
    empty = p1.overlap(market, monthly, reads, p1.rank_sum, True, {"none": ([lambda market, symbol, day: None], tp.last_value)}, WORLD_SPAN)
    assert empty["not_compared"] == ["none"] and empty["passes"] is False


def test_a_member_without_a_spot_pair_is_an_unfilled_cell_and_not_a_blocked_run():
    market, _ = _world(no_spot=("C03USDT", "C05USDT"))
    monthly = td.monthly_top10(market, WORLD_SPAN)
    cover = tp.coverage(market, monthly, _reads(), WORLD_SPAN)["years"]["2022"]
    held = sum(1 for d, members in tp.decisions(monthly, WORLD_SPAN) if d.year == 2022 for s in members if s in ("C03USDT", "C05USDT"))
    assert held > 0 and cover["filled"] == cover["cells"] - held, "no pair: no spot leg on that member-day"
    assert cover["leg_shares"][0] < 1.0 == cover["leg_shares"][1]
    assert p1.without_values(market, td.monthly_top10(market)) == [], "the series are loaded: this is a count, not a stop"
    whole, _ = _world()
    assert tp.coverage(whole, td.monthly_top10(whole, WORLD_SPAN), _reads(), WORLD_SPAN)["years"]["2022"]["share"] == 1.0
    # a book laid beside ranks P1's own names: a member with no spot leg is in neither book, though it has the reading
    registry = sl.lab.variables()
    flow = registry["taker_level_30"][1]
    others = p1.others_of(["taker_level_30"], {})
    got = p1.overlap(market, monthly, _reads(), p1.rank_sum, p1.LONG_HIGH, others, WORLD_SPAN)["beside"]["taker_level_30"]
    on_own, on_all, strangers = [], [], 0
    for day, members in tp.decisions(monthly, WORLD_SPAN):
        own, _ = tp.week(market, members, day, _reads(), p1.rank_sum, long_high=True, offset=False)
        if not own:
            continue
        beside, _ = tp.week(market, members, day, [*_reads(), flow], tp.last_value, long_high=True, offset=False)
        loose, _ = tp.week(market, members, day, [flow], tp.last_value, long_high=True, offset=False)
        assert not {"C03USDT", "C05USDT"} & (set(beside) | set(own))
        strangers += len({"C03USDT", "C05USDT"} & set(loose))
        if beside:
            on_own.append(tp._cosine(own, beside))
        if loose:
            on_all.append(tp._cosine(own, loose))
    assert got["decisions"] == len(on_own) > 0 and got["median"] == round(statistics.median(on_own), 4)
    assert strangers > 0 and got["median"] != round(statistics.median(on_all), 4), "ranking every name with the reading is another book"


def test_the_positioning_values_attached_are_the_recorded_loaders_for_the_named_coins_cut_at_the_end(tmp_path):
    market, names = _world(coins=4)
    _write_positioning(tmp_path, market.metrics)
    end = date(2021, 12, 31)
    wanted = [names[0], names[2], "GONEUSDT"]
    bare, _ = _world(coins=4)
    bare.metrics = {}
    got = p1.attach_positioning(bare, tmp_path, wanted, end).metrics
    recorded = {s: {d: v for d, v in days.items() if d <= end} for s, days in ms.load_daily(tmp_path).items()}
    assert got == {s: recorded[s] for s in (names[0], names[2])}, "what hold_positioning attaches, for these coins alone"
    assert max(got[names[0]]) == end and set(got) == {names[0], names[2]}, "nothing after the end; a coin without a file is left out"
    registry = sl.lab.variables()
    day = date(2021, 11, 7)
    for name in ("oi_growth_30", "ls_level_30", "taker_level_30"):
        assert registry[name][1](bare, names[2], day) == registry[name][1](market, names[2], day) is not None
        assert registry[name][1](bare, names[1], day) is None


def test_the_last_day_sees_the_spot_flow_and_a_market_past_the_span_is_refused(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    assert p1.last_day(market) == sl.lab.last_day(market) == date(2022, 7, 8)
    market.spot_flow["BTCUSDT"][date(2022, 9, 1)] = (0.5, 1.0)
    assert sl.lab.last_day(market) == date(2022, 7, 8) and p1.last_day(market) == date(2022, 9, 1)
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(p1.lab, "hold_spot_flow", lambda cache, span: market)
    monkeypatch.setattr(p1, "SPAN", (date(2020, 1, 1), date(2022, 7, 8)))
    monkeypatch.setattr(p1, "doors", lambda *a, **k: pytest.fail("nothing is counted past the span"))
    assert p1.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)]) == p1.EXIT_USAGE
    said = capsys.readouterr()
    assert said.out == "" and "past the search span" in said.err


def test_the_command_refuses_what_it_cannot_read(monkeypatch, capsys, tmp_path):
    assert p1.main(["doors"]) == p1.EXIT_USAGE
    assert p1.main(["doors", "--members", str(tmp_path / "missing.json")]) == p1.EXIT_USAGE
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {}}), encoding="utf-8")
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    monkeypatch.setattr(p1.lab, "hold_spot_flow", lambda *a, **k: pytest.fail("no market is loaded on the host"))
    assert p1.main(["doors", "--members", str(members)]) == p1.EXIT_USAGE, "host: never"
    assert "refused" in capsys.readouterr().err
    market, _ = _world()
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(p1.lab, "hold_spot_flow", lambda cache, span: None)
    assert p1.main(["doors", "--members", str(members), "--cache", str(tmp_path)]) == p1.EXIT_BLOCKED
    assert capsys.readouterr().out == "", "a piece of the market is missing: not a result"
    monkeypatch.setattr(p1.lab, "hold_spot_flow", lambda cache, span: market)
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    assert p1.main(["doors", "--members", str(moved), "--cache", str(tmp_path)]) == p1.EXIT_BLOCKED, "another universe"
    captured = capsys.readouterr()
    assert captured.out == "" and "not the recorded one" in captured.err


def test_a_series_that_was_not_loaded_blocks_the_run_and_closes_nothing(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(p1, "doors", lambda *a, **k: pytest.fail("nothing is counted on a market without its series"))

    def run(market, cache):
        monkeypatch.setattr(p1.lab, "hold_spot_flow", lambda cache_, span: market)
        code = p1.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(cache)])
        return code, capsys.readouterr()

    whole, _ = _world()
    full = tmp_path / "full"
    _write_positioning(full, whole.metrics)
    code, said = run(_world()[0], tmp_path / "no-positioning-files")
    assert code == p1.EXIT_BLOCKED and said.out == "", "no output: the launcher reads this as a run that did not stand"
    assert all(name in said.err for name in ("taker_level_30", "oi_growth_30", "ls_level_30")) and "spot_share_30" not in said.err
    no_flow, _ = _world()
    no_flow.spot_flow = {}
    code, said = run(no_flow, full)
    assert code == p1.EXIT_BLOCKED and said.out == "" and "spot_taker_share_30" in said.err and "taker_buy_share_30" not in said.err
    no_perp_flow, _ = _world()
    no_perp_flow.trade_flow = {}
    code, said = run(no_perp_flow, full)
    assert code == p1.EXIT_BLOCKED and said.out == "" and "taker_buy_share_30" in said.err
    assert p1.without_values(whole, td.monthly_top10(whole)) == [], "the toy world feeds both legs and every listed book"


def test_the_doors_run_end_to_end_on_the_spot_flow_market_and_read_no_return(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    market.bars["ZZZUSDT"] = {d: xsb.Bar(open=b.open, close=b.close, quote_volume=1.0, high=b.high, low=b.low)
                              for d, b in market.bars["BTCUSDT"].items()}       # never among the ten
    market.funding["ZZZUSDT"] = list(market.funding["BTCUSDT"])
    positioning = {**market.metrics, "ZZZUSDT": market.metrics["BTCUSDT"]}
    market.metrics = {}
    _write_positioning(tmp_path, positioning)
    asked = {}

    def hold(cache, span):
        asked.update(cache=cache, span=span)
        return market

    def never(*args, **kwargs):
        raise AssertionError("a return was read")

    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(p1.lab, "hold_spot_flow", hold)
    monkeypatch.setattr(p1.lab, "hold", lambda *a, **k: pytest.fail("the spot-flow loader is the one that is called"))
    for name in ("measure", "simulate_held", "decision_ics"):
        monkeypatch.setattr(sl, name, never)
    monkeypatch.setattr(xsb, "simulate", never)
    monkeypatch.setattr(tb, "one_book", never)
    monkeypatch.setattr(tp, "simulated", never)
    monkeypatch.setattr(tp, "measure_p2", never)
    attach = p1.attach_positioning

    def attached(market_, cache, symbols, end):
        asked.update(positioning=(cache, sorted(symbols), end))
        return attach(market_, cache, symbols, end)

    monkeypatch.setattr(p1, "attach_positioning", attached)
    code = p1.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    held = {s for members in td.monthly_top10(market).values() for s in members}
    assert asked == {"cache": tmp_path, "span": sl.SPAN, "positioning": (tmp_path, sorted(held), sl.SPAN[1])}
    assert held == set(market.bars) - {"ZZZUSDT"}, "a coin the universe never holds has a file and is not read"
    assert set(market.metrics) == held and max(max(v) for v in market.metrics.values()) <= sl.SPAN[1], "the universe's coins only"
    assert out["spec"] == "TOP10_PAIR_P1_V0.1" and out["command"] == "doors" and out["reads_returns"] is False
    assert set(out["overlap"]["beside"]) == set(p1.listed()) | {"m04_rank_sum"} and out["score"]["long_high"] is True
    assert out["outcome"] == "CLOSED" and code == p1.EXIT_BLOCKED, "the toy world has no 2020, 2023 or 2024"
    assert out["closed_at"] == "standing" and out["coverage"]["passes"] is False
    assert set(out["coverage"]["years"]) == {"2020", "2021", "2022", "2023", "2024"}
    assert out["overlap"]["beside"]["spot_taker_share_30"]["median"] > 0 > out["overlap"]["beside"]["taker_buy_share_30"]["median"]
    monkeypatch.setattr(p1, "doors", lambda *a, **k: {"outcome": "PASS"})
    assert p1.main(["doors", "--members", str(_members(tmp_path, market)), "--cache", str(tmp_path)]) == p1.EXIT_OK


def test_the_outcome_names_the_first_door_not_passed(monkeypatch):
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    for closed in (None, "standing", "coverage", "overlap"):
        monkeypatch.setattr(p1, "standing", lambda *a, closed=closed, **k: {"passes": closed != "standing"})
        monkeypatch.setattr(tp, "coverage", lambda *a, closed=closed, **k: {"passes": closed not in ("standing", "coverage")})
        monkeypatch.setattr(p1, "overlap", lambda *a, closed=closed, **k: {"passes": closed is None})
        out = p1.doors(market, monthly, WORLD_SPAN)
        assert (out["outcome"], out["closed_at"]) == (("PASS", None) if closed is None else ("CLOSED", closed))
