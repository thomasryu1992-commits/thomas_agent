"""P2 on the top-10 book, up to the doors that read no return (STRATEGY_DISCOVERY_LOOP_V0.1 section 246)."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, timedelta

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import strategy_ladder as sl
from scripts.research import top10_book as tb
from scripts.research import top10_door as td
from scripts.research import top10_ladder as lad
from scripts.research import top10_pair as tp

WORLD_SPAN = (date(2021, 7, 1), date(2022, 6, 30))
SUNDAY = date(2021, 9, 5)


def _stamp(day: date) -> int:
    return int((day - date(1970, 1, 1)).total_seconds() * 1000) + 3600 * 1000


def _world(*, coins: int = 12, wild: tuple[str, ...] = (), flow_from: dict[str, date] | None = None):
    """Bitcoin and ``coins`` others from 2021-01, each on its own cycle. Volume and trade size each move on a cycle
    of their own, so the two legs order the coins differently week by week. ``flow_from`` starts a coin's
    trade-flow rows late."""
    start, end = date(2021, 1, 1), date(2022, 7, 8)
    days = [start + timedelta(days=k) for k in range((end - start).days + 1)]
    names = ["BTCUSDT"] + [f"C{i:02d}USDT" for i in range(coins)]
    bars, flow = {}, {}
    for i, symbol in enumerate(names):
        price, out, rows = 100.0, {}, {}
        for k, day in enumerate(days):
            move = 0.01 * math.sin(k / (3 + i)) + 0.004 * math.cos(k * (i + 1) / 7)
            if symbol in wild and day.day in (1, 15):
                move = 0.6
            volume = (1e9 - i * 1e6) * (1 + 0.3 * math.sin(k / (17 + 2 * i)))
            out[day] = xsb.Bar(open=price, close=price * (1 + move), quote_volume=volume,
                               high=price * 1.02, low=price * 0.98)
            if day >= (flow_from or {}).get(symbol, start):
                rows[day] = (0.5, 1000.0 * (1 + 0.3 * math.cos(k / (11 + 3 * i))))
            price *= 1 + move
        bars[symbol], flow[symbol] = out, rows
    funding = {s: [(_stamp(day), 0.00001) for day in days] for s in names}
    market = xsb.Market(bars=bars, funding=funding)
    market.trade_flow = flow
    return market, names


def _by_index(market, symbol, day):
    return 5.5 if symbol == "BTCUSDT" else float(int(symbol[1:3]))


def _legs():
    registry = sl.lab.variables()
    return [registry[name][1] for name, _way in tp.LEGS]


def test_the_registered_values_are_the_frames_and_the_list_is_built_by_code():
    assert tp.LEGS == (("volume_growth_30", 1), ("trade_size_growth_30", -1)) and tp.LONG_HIGH is False
    assert (tp.COVER_SHARE, tp.OVERLAP_MAX, tp.MIN_COMPARED) == (0.90, 0.5, 20)
    listed = tp.beside()
    struck = {name for (tier, name) in sl.lab.SPREAD_NO_BOOK if tier == "*"}
    assert len(struck) == 9 and set(listed[:9]) == struck, "the nine struck on every tier, read from the code"
    assert listed[9:] == ("volume_growth_30", "trade_size_growth_30", "trade_size_30"), "the two legs and the nearest record"
    assert len(set(listed)) == 12 and set(listed) <= set(sl.lab.variables())


def test_a_changed_strike_list_stops_the_run(monkeypatch):
    more = {**sl.lab.SPREAD_NO_BOOK, ("*", "illiquidity_30"): "x"}
    monkeypatch.setattr(sl.lab, "SPREAD_NO_BOOK", more)
    with pytest.raises(ValueError, match="not the registered 9"):
        tp.beside()


def test_the_score_adds_one_rank_and_one_reversed_rank_and_ties_fall_to_the_name():
    rows = {"A": [3.0, 9.0], "B": [1.0, 5.0], "C": [2.0, 1.0]}
    assert tp.rank_sum(rows) == {"A": 3 + 1, "B": 1 + 2, "C": 2 + 3}, "high volume growth and low size growth score high"
    same = {"B": [1.0, 4.0], "A": [1.0, 4.0], "C": [2.0, 5.0]}
    assert tp.ascending_ranks({s: r[0] for s, r in same.items()}) == {"A": 1, "B": 2, "C": 3}, "equal values: name order"
    assert tp.rank_sum(same) == {"A": 1 + 3, "B": 2 + 2, "C": 3 + 1}, "the reversed leg is (names + 1) less its rank"
    weights, _ = tb.book_weights(dict.fromkeys("abcdef", 4.0), dict.fromkeys("abcdef", 1.0), dict.fromkeys("abcdef", 0.0),
                                 long_high=False)
    assert weights["a"] > 0 > weights["f"], "an equal sum is ordered by name, and the high side is sold"


def test_one_variable_through_this_weigher_is_the_books_own_week():
    market, names = _world(coins=9, wild=("C00USDT",))
    ours, parts = tp.week(market, names[:10], SUNDAY, [_by_index], tp.first_value, long_high=True, offset=True)
    theirs = tb.book(_by_index, lambda _day: 1)(market, names[:10], SUNDAY, "x")
    assert ours == pytest.approx(theirs) and set(ours) == set(theirs) and parts["names"] == 9
    assert "C00USDT" not in ours, "tail-out is the book's"
    monthly = td.monthly_top10(market, WORLD_SPAN)
    mine = tp.standing(market, monthly, [_by_index], tp.first_value, WORLD_SPAN)
    book = tb.standing(market, monthly, _by_index, WORLD_SPAN)
    for year, row in book["years"].items():
        assert (mine["years"][year]["decisions"], mine["years"][year]["stood"]) == (row["decisions"], row["stood"])
        assert mine["years"][year]["names"] == row["names"]


def test_the_compared_weights_leave_the_offset_out_and_keep_bitcoins_seat():
    market, names = _world(coins=9)
    whole, _ = tp.week(market, names[:10], SUNDAY, [_by_index], tp.first_value, long_high=True, offset=True)
    sides, _ = tp.week(market, names[:10], SUNDAY, [_by_index], tp.first_value, long_high=True, offset=False)
    assert "BTCUSDT" in sides, "Bitcoin is a ranked name here: its seat stays"
    assert sum(w for w in sides.values() if w > 0) == pytest.approx(1.0) and sum(w for w in sides.values() if w < 0) == pytest.approx(-1.0)
    assert {s: w for s, w in whole.items() if s != "BTCUSDT"} == pytest.approx({s: w for s, w in sides.items() if s != "BTCUSDT"})
    assert whole["BTCUSDT"] != pytest.approx(sides["BTCUSDT"]), "the whole book's Bitcoin carries the offset too"
    alts, _ = tp.week(market, names[1:10], SUNDAY, [_by_index], tp.first_value, long_high=True, offset=False)
    assert "BTCUSDT" not in alts, "no seat that week and no offset: no Bitcoin"


def test_the_pair_ranks_only_names_with_both_legs_and_every_other_book_ranks_those_names():
    late = {"C03USDT": date(2021, 8, 20)}                                # under two lookbacks of flow at the decision
    market, names = _world(coins=9, flow_from=late)
    rows, vols, betas = tp.rankable(market, names[:10], SUNDAY, _legs())
    assert "C03USDT" not in rows and len(rows) == 9 and set(vols) == set(betas) == set(rows)
    own, parts = tp.week(market, names[:10], SUNDAY, _legs(), tp.rank_sum, long_high=tp.LONG_HIGH, offset=False)
    assert parts["names"] == 9 and "C03USDT" not in own
    other = tp.laid_beside(market, names[:10], SUNDAY, _legs(), _by_index)
    assert "C03USDT" not in other, "a book laid beside the pair has the pair's names, though its own variable has a value there"
    assert set(other) < set(rows) and len(other) == 8, "the middle of nine sits out"
    assert other["C08USDT"] > 0 > other["C00USDT"], "long its high side"
    five = tp.week(market, names[:6], SUNDAY, _legs(), tp.rank_sum, long_high=tp.LONG_HIGH, offset=False)
    assert five == ({}, {}), "five names with both legs: a flat week, as the book has it"


def test_the_three_lines_hold_at_their_exact_values():
    def years(stood):
        return {y: {"decisions": 50, "stood": stood} for y in tb.STAND_YEARS}
    assert tp.stands(years(40)) and not tp.stands(years(39)), "80% of a year's decisions stands"
    assert not tp.stands({y: {"decisions": 50, "stood": 50} for y in tb.STAND_YEARS[:-1]}), "a registered year without decisions"
    assert tp.covers({2020: {"cells": 100, "filled": 90}}) and not tp.covers({2020: {"cells": 1000, "filled": 899}})
    assert not tp.covers({2020: {"cells": 100, "filled": 100}, 2021: {"cells": 0, "filled": 0}}), "a year without a cell"
    assert not tp.covers({})

    def row(median, decisions=tp.MIN_COMPARED):
        return {"decisions": decisions, "median": median, "share_at_or_over": None}
    assert tp.apart({"a": row(0.4999), "b": row(-0.4999)})
    assert not tp.apart({"a": row(0.5)}) and not tp.apart({"a": row(-0.5)}), "0.5 of either sign is the same book"
    assert tp.same_books({"a": row(-0.62), "b": row(0.1)}) == ["a"]
    assert not tp.apart({"a": row(0.1, tp.MIN_COMPARED - 1)}) and tp.thin({"a": row(0.1, 19), "b": row(0.1)}) == ["a"]
    assert not tp.apart({"a": row(None, 0)}) and not tp.apart({}), "a book that was never compared does not pass"


def test_coverage_counts_member_days_with_a_bar_and_both_legs():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    always = lambda market, symbol, day: 1.0                             # noqa: E731
    gap = lambda market, symbol, day: None if symbol == "C03USDT" and day.year == 2021 else 1.0   # noqa: E731
    cover = tp.coverage(market, monthly, [always, gap], WORLD_SPAN)
    first, second = cover["years"]["2021"], cover["years"]["2022"]
    weeks = [(d, members) for d, members in tp.decisions(monthly, WORLD_SPAN) if d.year == 2021]
    held = sum(1 for _, members in weeks if "C03USDT" in members)
    assert 0 < held and first["cells"] == 10 * len(weeks), "every member has a bar: ten cells a decision"
    assert first["filled"] == first["cells"] - held, "a member-day without one leg is not filled"
    assert first["leg_shares"] == [1.0, round(first["filled"] / first["cells"], 4)] and second["share"] == 1.0
    assert cover["passes"] is (first["filled"] >= tp.COVER_SHARE * first["cells"])
    late, _ = _world(flow_from={"C03USDT": date(2021, 12, 1)})
    real = tp.coverage(late, td.monthly_top10(late, WORLD_SPAN), _legs(), WORLD_SPAN)["years"]
    assert real["2021"]["leg_shares"][0] == 1.0 > real["2021"]["leg_shares"][1], "the registered leg needs its flow rows"
    assert real["2022"]["share"] < 1.0, "sixty days of flow are needed before the leg has a value"
    del market.bars[weeks[0][1][0]][weeks[0][0]]
    less = tp.coverage(market, monthly, [always, gap], WORLD_SPAN)["years"]["2021"]
    assert less["cells"] == first["cells"] - 1, "a member without a bar on the day is not a cell"
    whole = tp.coverage(market, monthly, _legs(), (date(2020, 1, 1), date(2022, 6, 30)))
    assert whole["years"]["2020"]["cells"] == 0 and whole["passes"] is False, "a span year with no member-day does not pass"


def test_a_book_laid_beside_itself_is_itself_and_the_reversed_leg_is_its_mirror():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    legs = _legs()
    one = tp.overlap(market, monthly, [legs[0]], tp.first_value, {"itself": legs[0]}, WORLD_SPAN)
    assert one["beside"]["itself"]["median"] == pytest.approx(-1.0), "the score's book sells high; a listed book buys high"
    assert one["same_book_as"] == ["itself"] and one["passes"] is False and one["leg_rank_correlation_median"] is None
    pair = tp.overlap(market, monthly, legs, tp.rank_sum, {"first": legs[0], "second": legs[1]}, WORLD_SPAN)
    assert pair["beside"]["first"]["median"] < 0 < pair["beside"]["second"]["median"], "each leg on the side the score gives it"
    assert pair["decisions_with_a_book"] == pair["beside"]["first"]["decisions"] > tp.MIN_COMPARED
    assert -1.0 <= pair["leg_rank_correlation_median"] <= 1.0


def test_a_listed_book_without_values_is_not_compared_and_the_door_does_not_pass():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    out = tp.overlap(market, monthly, _legs(), tp.rank_sum, {"empty": lambda market, symbol, day: None}, WORLD_SPAN)
    assert out["beside"]["empty"] == {"decisions": 0, "median": None, "share_at_or_over": None}
    assert out["not_compared"] == ["empty"] and out["same_book_as"] == [] and out["passes"] is False


def test_the_command_refuses_what_it_cannot_read(monkeypatch, capsys, tmp_path):
    assert tp.main(["doors"]) == tp.EXIT_USAGE
    assert tp.main(["doors", "--members", str(tmp_path / "missing.json")]) == tp.EXIT_USAGE
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {}}), encoding="utf-8")
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    monkeypatch.setattr(tp.lab, "hold", lambda *a, **k: pytest.fail("no market is loaded on the host"))
    assert tp.main(["doors", "--members", str(members)]) == tp.EXIT_USAGE, "host: never"
    assert "refused" in capsys.readouterr().err
    market, _ = _world()
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(tp.lab, "hold", lambda cache, attach=False, flow=False: None)
    assert tp.main(["doors", "--members", str(members)]) == tp.EXIT_BLOCKED
    monkeypatch.setattr(tp.lab, "hold", lambda cache, attach=False, flow=False: market)
    monkeypatch.setattr(tp, "SPAN", (date(2021, 1, 1), date(2021, 12, 31)))
    assert tp.main(["doors", "--members", str(members)]) == tp.EXIT_USAGE, "a market past the span"
    monkeypatch.setattr(tp, "SPAN", sl.SPAN)
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    assert tp.main(["doors", "--members", str(moved)]) == tp.EXIT_BLOCKED, "another universe: nothing is counted"
    captured = capsys.readouterr()
    assert captured.out == "" and "not the recorded one" in captured.err


def test_a_series_that_was_not_loaded_blocks_the_run_and_closes_nothing(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(tp, "doors", lambda *a, **k: pytest.fail("nothing is counted on a market without its series"))

    def run(market):
        members = tmp_path / "members.json"
        members.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
        monkeypatch.setattr(tp.lab, "hold", lambda cache, attach=False, flow=False: market)
        code = tp.main(["doors", "--members", str(members)])
        return code, capsys.readouterr()

    bare, _ = _world()
    bare.trade_flow = {}
    code, said = run(bare)
    assert code == tp.EXIT_BLOCKED and said.out == "", "no output: the launcher reads this as a run that did not stand"
    assert "trade_size_growth_30" in said.err and "trade_size_30" in said.err and "volume_growth_30" not in said.err
    flat, _ = _world()
    for rows in flat.bars.values():
        for day, bar in rows.items():
            rows[day] = xsb.Bar(open=bar.open, close=bar.close, quote_volume=bar.quote_volume)
    code, said = run(flat)
    assert code == tp.EXIT_BLOCKED and said.out == "" and "range_30" in said.err and "spread_change_30" in said.err
    whole, _ = _world()
    assert tp.without_values(whole, td.monthly_top10(whole)) == [], "the toy world feeds both legs and all twelve books"


def test_the_doors_run_end_to_end_with_the_flow_attached_and_read_no_return(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    asked = {}

    def hold(cache, attach=False, flow=False):
        asked.update(attach=attach, flow=flow)
        return market

    def never(*args, **kwargs):
        raise AssertionError("a return was read")

    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(tp.lab, "hold", hold)
    for name in ("measure", "simulate_held", "decision_ics"):
        monkeypatch.setattr(sl, name, never)
    monkeypatch.setattr(xsb, "simulate", never)
    monkeypatch.setattr(tb, "one_book", never)
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    code = tp.main(["doors", "--members", str(members)])
    out = json.loads(capsys.readouterr().out)
    assert asked == {"attach": False, "flow": True}, "the perp bars and the trade-flow columns, nothing else"
    assert out["spec"] == "TOP10_PAIR_P2_V0.1" and out["reads_returns"] is False
    assert set(out["overlap"]["beside"]) == set(tp.beside()) and out["score"]["long_high"] is False
    assert out["outcome"] == "CLOSED" and code == tp.EXIT_BLOCKED, "the toy world has no 2020, 2023 or 2024"
    assert out["closed_at"] == "standing" and out["coverage"]["passes"] is False
    assert set(out["coverage"]["years"]) == {"2020", "2021", "2022", "2023", "2024"}
    assert out["overlap"]["beside"]["volume_growth_30"]["median"] < 0 < out["overlap"]["beside"]["trade_size_growth_30"]["median"]


def test_the_outcome_names_the_first_door_not_passed(monkeypatch):
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    passed = {"passes": True}
    for closed in (None, "standing", "coverage", "overlap"):
        monkeypatch.setattr(tp, "standing", lambda *a, **k: {"passes": closed != "standing"})
        monkeypatch.setattr(tp, "coverage", lambda *a, **k: {"passes": closed not in ("standing", "coverage")} if closed else passed)
        monkeypatch.setattr(tp, "overlap", lambda *a, **k: {"passes": closed is None})
        out = tp.doors(market, monthly, WORLD_SPAN)
        assert (out["outcome"], out["closed_at"]) == (("PASS", None) if closed is None else ("CLOSED", closed))


# --- the one measurement (section 248) ------------------------------------------------------------------------------


def _toy_null(tmp_path, monkeypatch):
    books = {f"t10b_fixed_{k:03d}": {"annual_sharpe": k / 1000 - 5, "cost_pct": 1.0, "funding_pct": 0.5,
                                     "max_drawdown": -0.2, "monthly_net": [0.01, -0.02]} for k in range(300)}
    path = tmp_path / "null.json"
    path.write_text(json.dumps({"books": books}), encoding="utf-8")
    monkeypatch.setattr(lad, "NULL_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    return path


def test_one_variable_through_the_measurement_is_the_null_books_own_row():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    read = td.planted(monthly, 1.0, 3, "fixed")
    theirs = tb.one_book(market, monthly, read, WORLD_SPAN)
    run = tp.simulated(market, monthly, [read], tp.first_value, long_high=theirs["long"] == "high", span=WORLD_SPAN)
    ours = lad.report(run["daily"], WORLD_SPAN)
    assert ours["annual_sharpe"] == theirs["annual_sharpe"] and ours["cost_pct"] == theirs["cost_pct"]
    assert ours["total_position_annual_pct"] == theirs["total_position_annual_pct"] and ours["funding_pct"] == theirs["funding_pct"]
    assert ours["max_drawdown"] == theirs["max_drawdown"], "the same engine, book, members and costs as a null book"
    assert sl.bs.annual_sharpe(run["daily"], *WORLD_SPAN)[1] == theirs["monthly_net"]
    stood = [parts for _, parts in run["log"] if parts]
    assert round(len(stood) / len(run["log"]), 4) == theirs["stood_share"]
    assert {k: v for k, v in run["report"].items()} == {k: ours[k] for k in run["report"]}, "strategy_ladder.measure's report"
    other = tp.simulated(market, monthly, [read], tp.first_value, long_high=theirs["long"] != "high", span=WORLD_SPAN)
    assert lad.report(other["daily"], WORLD_SPAN)["annual_sharpe"] != theirs["annual_sharpe"], "the side is given, not chosen"


def test_the_split_run_is_the_same_book_and_its_legs_are_the_three_sides():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    run = tp.simulated(market, monthly, _legs(), tp.rank_sum, long_high=tp.LONG_HIGH, span=WORLD_SPAN)
    assert lad.legs_hold(run["daily"], run["legs_daily"])["holds"]
    assert all("legs" not in row for row in run["daily"].values()), "the verdict run is the plain one"
    names = {leg for row in run["legs_daily"].values() for leg in row["legs"]}
    assert {leg.split("|")[0] for leg in names} == set(lad.SIDES) and "bitcoin|BTCUSDT" in names
    assert not any(leg.endswith("|BTCUSDT") and not leg.startswith("bitcoin") for leg in names), "Bitcoin is one leg"
    assert len(run["log"]) == len(tp.decisions(monthly, WORLD_SPAN)), "one log line a decision, from the first run only"
    day, weights = next((d, w) for d, m in tp.decisions(monthly, WORLD_SPAN)
                        if (w := tp.week(market, m, d, _legs(), tp.rank_sum, long_high=tp.LONG_HIGH, offset=True)[0]))
    entered = set(run["legs_daily"][day + timedelta(days=1)]["legs"])
    assert entered == {lad.leg_name("bitcoin" if s == "BTCUSDT" else "long" if w > 0 else "short", s) for s, w in weights.items()}
    assert any(leg.startswith("long|") for leg in entered) and any(leg.startswith("short|") for leg in entered)


def test_the_price_sign_reads_the_measurements_rows_and_shows_at_or_under_zero():
    day = date(2021, 3, 1)
    carried = {day: {"gross": -0.01, "cost": 0.0, "funding": 0.05, "net": 0.04}}
    assert tp.price_carries(carried, sl.SPAN) == {"price_annual_pct": -0.0605, "shows": True}, "as book_legs prints it"
    assert tp.price_carries(carried, sl.SPAN)["price_annual_pct"] == round(sl.book_legs(carried, sl.SPAN)["annual_pct"]["price"] * 0.6052, 4)
    nothing = {day: {"gross": 0.0, "cost": 0.0, "funding": 0.05, "net": 0.05}}
    assert tp.price_carries(nothing, sl.SPAN)["shows"], "exactly zero shows"
    earned = {day: {"gross": 0.01, "cost": 0.0, "funding": -0.005, "net": 0.005}}
    assert not tp.price_carries(earned, sl.SPAN)["shows"]


def test_the_outcome_needs_every_rung_and_no_sign_and_the_sheet_never_changes_it(monkeypatch):
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    fixed = {f"t10b_fixed_{k:03d}": {"annual_sharpe": -9.0, "cost_pct": 1.0, "funding_pct": 0.5, "max_drawdown": -0.2,
                                     "monthly_net": [0.0, -0.1]} for k in range(300)}
    real = tp.measure_p2(market, monthly, fixed, WORLD_SPAN)
    assert real["outcome"] == "CLOSED" and "2b_later_years" in real["closed_by"], "the toy world has no 2023 or 2024"
    assert "refused" not in real["sheet"] and set(real["rows"]) == {"daily", "legs_daily", "log"}
    assert len(real["rows"]["daily"]) == len(real["rows"]["legs_daily"]) > 300 and real["candidates_this_round"] == 1
    assert real["ladder"]["rungs"]["2c_beside_null"]["alpha"] == 0.05 and real["ladder"]["held_share"] == 0.6052
    own = tp.simulated(market, monthly, _legs(), tp.rank_sum, long_high=False, span=WORLD_SPAN)
    assert real["rows"]["daily"] == tp._rows(own["daily"]), "the registered score on the registered side, and no other"
    assert real["rows"]["log"] == [[day.isoformat(), parts] for day, parts in own["log"]]
    assert real["line4_price_carries"] == tp.price_carries(own["daily"], WORLD_SPAN)
    assert real["ladder"] == lad.verdict(own["daily"], [-9.0] * 300, WORLD_SPAN, candidates=1)
    assert real["sheet"] == lad.sheet(own["daily"], own["legs_daily"], own["log"], fixed, WORLD_SPAN)
    for passes, shows, outcome, closed_by in ((True, False, "PASS", []), (True, True, "CLOSED", ["line4_price_carries"]),
                                              (False, False, "CLOSED", ["2a_entry"]),
                                              (False, True, "CLOSED", ["2a_entry", "line4_price_carries"])):
        monkeypatch.setattr(lad, "verdict", lambda *a, passes=passes, **k: {"passes": passes, "missed": [] if passes else ["2a_entry"]})
        monkeypatch.setattr(tp, "price_carries", lambda *a, shows=shows, **k: {"shows": shows})
        out = tp.measure_p2(market, monthly, fixed, WORLD_SPAN)
        assert (out["outcome"], out["closed_by"]) == (outcome, closed_by)
    monkeypatch.setattr(lad, "verdict", lambda *a, **k: {"passes": True, "missed": []})
    monkeypatch.setattr(tp, "price_carries", lambda *a, **k: {"shows": False})
    monkeypatch.setattr(lad, "sheet", lambda *a, **k: (_ for _ in ()).throw(KeyError("a sheet bug")))
    out = tp.measure_p2(market, monthly, fixed, WORLD_SPAN)
    assert out["outcome"] == "PASS" and "KeyError" in out["sheet"]["refused"], "the sheet describes; the verdict stands"
    monkeypatch.setattr(lad, "sheet", lambda *a, **k: {"refused": "the legs do not sum to the book's net"})
    assert tp.measure_p2(market, monthly, fixed, WORLD_SPAN)["outcome"] == "PASS"


def test_a_split_run_that_fails_leaves_the_verdict_run_and_refuses_only_the_sheet(monkeypatch):
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    fixed = {f"t10b_fixed_{k:03d}": {"annual_sharpe": -9.0, "cost_pct": 1.0, "funding_pct": 0.5, "max_drawdown": -0.2,
                                     "monthly_net": [0.0, -0.1]} for k in range(300)}
    whole = tp.measure_p2(market, monthly, fixed, WORLD_SPAN)
    engine = sl.simulate_held

    def breaks_when_split(*args, **kwargs):
        if kwargs.get("leg_of") is not None:
            raise KeyError("a split bug")
        return engine(*args, **kwargs)

    monkeypatch.setattr(sl, "simulate_held", breaks_when_split)
    out = tp.measure_p2(market, monthly, fixed, WORLD_SPAN)
    assert out["ladder"] == whole["ladder"] and out["outcome"] == whole["outcome"] and out["closed_by"] == whole["closed_by"]
    assert out["rows"]["daily"] == whole["rows"]["daily"] and out["rows"]["legs_daily"] == {}
    assert out["rows"]["log"] == whole["rows"]["log"] and len(out["rows"]["log"]) > 30, "the first run's log is kept"
    assert "refused" in out["sheet"] and "KeyError" in out["sheet"]["split_failed"]


def test_a_report_the_ladder_reads_differently_stops_the_measurement(monkeypatch):
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    real = lad.report
    monkeypatch.setattr(lad, "report", lambda daily, span: {**real(daily, span), "cost_pct": -1.0})
    with pytest.raises(ValueError, match="does not read the rows"):
        tp.simulated(market, monthly, _legs(), tp.rank_sum, long_high=tp.LONG_HIGH, span=WORLD_SPAN)


def test_measure_refuses_without_the_recorded_null_and_runs_end_to_end_with_it(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(tp.lab, "hold", lambda *a, **k: pytest.fail("no market is loaded for a refused command"))
    assert tp.main(["measure", "--members", str(members)]) == tp.EXIT_USAGE, "no null file named"
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"books": {}}), encoding="utf-8")
    assert tp.main(["measure", "--members", str(members), "--null", str(other)]) == tp.EXIT_USAGE, "not the recorded file"
    assert "sha256" in capsys.readouterr().err
    null = _toy_null(tmp_path, monkeypatch)
    asked = {}

    def hold(cache, attach=False, flow=False):
        asked.update(attach=attach, flow=flow)
        return market

    monkeypatch.setattr(tp.lab, "hold", hold)
    monkeypatch.setattr(tb, "one_book", lambda *a, **k: pytest.fail("the side is never chosen from the data"))
    monkeypatch.setattr(sl, "decision_ics", lambda *a, **k: pytest.fail("the side is never chosen from the data"))
    code = tp.main(["measure", "--members", str(members), "--null", str(null)])
    out = json.loads(capsys.readouterr().out)
    assert asked == {"attach": False, "flow": True} and out["command"] == "measure" and "once" in out["reads"]
    assert code == tp.EXIT_BLOCKED and out["outcome"] == "CLOSED", "the toy world cannot pass the later years"
    assert out["ladder"]["held_share"] == 0.6052 and out["ladder"]["rungs"]["2c_beside_null"]["null_books"] == 300
    assert set(out["ladder"]["rungs"]) == {"2a_entry", "2b_later_years", "2c_beside_null", "3_stability"}
    assert out["score"] == {"legs": [["volume_growth_30", 1], ["trade_size_growth_30", -1]], "long_high": False}
    assert set(out["sheet"]) >= {"1_sources", "2_sides", "3_years", "4_coins", "5_turnover", "6_bad_stretches", "7_seat", "beside_null_median"}
    net = sum(row["net"] for row in out["rows"]["daily"].values())
    assert sum(sum(row["legs"].values()) for row in out["rows"]["legs_daily"].values()) == pytest.approx(net)
    monkeypatch.setattr(tp, "measure_p2", lambda *a, **k: {"outcome": "PASS"})
    assert tp.main(["measure", "--members", str(members), "--null", str(null)]) == tp.EXIT_OK
    assert json.loads(capsys.readouterr().out)["outcome"] == "PASS"
    bare, _ = _world()
    bare.trade_flow = {}
    monkeypatch.setattr(tp.lab, "hold", lambda cache, attach=False, flow=False: bare)
    assert tp.main(["measure", "--members", str(members), "--null", str(null)]) == tp.EXIT_BLOCKED
    assert capsys.readouterr().out == "", "a market without its series: nothing is measured"
