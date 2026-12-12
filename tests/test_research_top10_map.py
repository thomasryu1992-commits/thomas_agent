"""The registered variables' map on the top ten (STRATEGY_DISCOVERY_LOOP_V0.1 sections 255 - 256)."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import signal_lab as lab
from scripts.research import top10_door as td
from scripts.research import top10_map as tm
from scripts.research import top10_pair as tp

WORLD_SPAN = (date(2021, 7, 1), date(2022, 6, 30))
READ = ("illiquidity_30", "spread_30", "spread_position_30", "spread_7", "spread_14", "spread_90",
        "funding_change_30", "funding_position_30",
        "spot_share_30", "spot_share_change_30", "spot_share_position_30",
        "trade_size_30", "taker_buy_share_change_30", "taker_buy_share_position_30",
        "premium_30", "premium_change_30", "premium_position_30", "premium_7", "premium_14", "premium_90",
        "spot_trade_size_30", "spot_taker_share_change_30", "spot_taker_share_position_30",
        "spot_taker_share_7", "spot_taker_share_14", "spot_taker_share_90",
        "price_delay_30", "volume_peak_share_30")
OUT = ("momentum_7", "momentum_30", "momentum_90", "momentum_change_30", "momentum_position_30", "residual_momentum_30",
       "oi_growth_30", "ls_level_30",
       "top_level_30", "divergence_30", "taker_level_30", "ls_change_30", "top_change_30", "taker_change_30",
       "ls_position_30", "top_position_30", "taker_position_30", "imbalance_1_30", "imbalance_5_30", "depth_growth_30",
       "vol_30", "idio_vol_30", "max_30", "skew_30", "range_30", "beta_30", "extreme_days_30", "spread_change_30",
       "trade_size_position_30",
       "volume_growth_30", "trade_size_growth_30", "spot_taker_share_30", "taker_buy_share_30",
       "funding_30", "funding_7", "listing_age")


def _stamp(day: date) -> int:
    return int((day - date(1970, 1, 1)).total_seconds() * 1000) + 3600 * 1000


def _world(*, coins: int = 12, drift: float = 0.0, end: date = date(2022, 7, 8)):
    """Bitcoin and ``coins`` others from 2021-01 with everything the map's run attaches: the perp's trade flow, a
    spot pair with its own flow, a premium index and the hourly values. Every series moves on a cycle of its own,
    so each variable orders the coins differently week by week. ``drift`` adds a daily move that grows with the
    coin's number: a slow characteristic that the next week's return follows."""
    start = date(2021, 1, 1)
    days = [start + timedelta(days=k) for k in range((end - start).days + 1)]
    names = ["BTCUSDT"] + [f"C{i:02d}USDT" for i in range(coins)]
    bars, flow, spot, spot_flow, premium, hourly, funding = {}, {}, {}, {}, {}, {}, {}
    for i, symbol in enumerate(names):
        price = 100.0
        bars[symbol], flow[symbol], spot[symbol], spot_flow[symbol], premium[symbol] = {}, {}, {}, {}, {}
        funding[symbol] = []
        if symbol != "BTCUSDT":
            hourly[symbol] = {}
        for k, day in enumerate(days):
            move = 0.01 * math.sin(k / (3 + i)) + 0.004 * math.cos(k * (i + 1) / 7) + drift * i
            volume = (1e9 - i * 1e6) * (1 + 0.3 * math.sin(k / (17 + 2 * i)))
            bars[symbol][day] = xsb.Bar(open=price, close=price * (1 + move), quote_volume=volume,
                                        high=price * (1.02 + 0.01 * math.sin(k / (5 + i))), low=price * 0.98)
            flow[symbol][day] = (0.5 + 0.1 * math.sin(k / (13 + i)), 1000.0 * (1 + 0.3 * math.cos(k / (11 + 3 * i))))
            spot[symbol][day] = xsb.Bar(open=price, close=price * (1 + move),
                                        quote_volume=volume * (0.3 + 0.1 * math.cos(k / (19 + i))))
            spot_flow[symbol][day] = (0.5 + 0.1 * math.cos(k / (9 + 2 * i)), 500.0 * (1 + 0.2 * math.sin(k / (7 + i))))
            premium[symbol][day] = 0.0005 * math.sin(k / (10 + i))
            funding[symbol].append((_stamp(day), 0.0001 * math.cos(k / (8 + i))))
            if symbol != "BTCUSDT":
                hourly[symbol][day] = {"price_delay_30": 0.5 + 0.3 * math.sin(k / (12 + i)),
                                       "volume_peak_share_30": 0.3 + 0.1 * math.cos(k / (14 + i))}
            price *= 1 + move
    market = xsb.Market(bars=bars, funding=funding)
    market.trade_flow, market.spot, market.spot_flow, market.premium, market.hourly_values = flow, spot, spot_flow, premium, hourly
    market.spot_of = {s: (s, 1.0) for s in names}
    return market, names


def _monthly(market):
    return td.monthly_top10(market, WORLD_SPAN)


def _members(tmp_path, market):
    path = tmp_path / "members.json"
    path.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    return path


def _cell(name, t, steady=0.9, mean=None):
    return {"variable": name, "group": "x", "tier": "top10", "horizon_days": 7, "scenario": "all", "decisions": 50,
            "spells": 1, "too_few": False, "mean_rank_correlation": (0.01 * t if mean is None else mean), "t": t,
            "positive_share": 0.5, "rank_persistence": steady}


def test_the_registered_split_is_twenty_eight_read_and_thirty_six_out():
    assert tm.READ == READ and len(set(READ)) == 28, "the names, written out: a list rebuilt by the same subtraction catches nothing"
    out = [name for names in tm.OUT.values() for name in names]
    assert sorted(out) == sorted(OUT) and len(set(OUT)) == 36 and not set(OUT) & set(READ)
    assert [len(names) for names in tm.OUT.values()] == [8, 12, 9, 4, 2, 1], "one group a clause, in section 255.3's order"
    registry = lab.variables()
    assert len(registry) == 64 and set(READ) | set(OUT) == set(registry)
    assert set(tm.OUT[tm.STRUCK_GROUP]) == {name for (tier, name) in lab.SPREAD_NO_BOOK if tier == "*"}
    names = tm.read_names()
    assert tuple(names) == READ and all(names[n][0] == registry[n][0] for n in READ)
    assert (tm.HORIZON, tm.SCENARIO, tm.TIER, tm.SPAN) == (7, "all", "top10", lab.SPAN)
    assert tm.COVER_SHARE == 0.90 and tm.COVER_SHARE is tp.COVER_SHARE, "the frame's line, the pair doors' object"
    assert len(lab.controls()) == 124 and lab.MIN_PERSISTENCE == 0.5 and lab.MIN_NAMES == 8 and lab.MIN_DECISIONS == 20


def test_a_changed_registry_or_strike_list_stops_the_run(monkeypatch):
    registry = lab.variables()
    monkeypatch.setattr(lab, "variables", lambda: {**registry, "new_30": registry["illiquidity_30"]})
    with pytest.raises(ValueError, match="new_30"):
        tm.read_names()
    monkeypatch.setattr(lab, "variables", lambda: {k: v for k, v in registry.items() if k != "premium_90"})
    with pytest.raises(ValueError, match="premium_90"):
        tm.read_names()
    monkeypatch.setattr(lab, "variables", lambda: registry)
    monkeypatch.setattr(lab, "SPREAD_NO_BOOK", {**lab.SPREAD_NO_BOOK, ("*", "illiquidity_30"): "x"})
    with pytest.raises(ValueError, match="struck on every tier"):
        tm.read_names()
    monkeypatch.undo()
    monkeypatch.setattr(tm, "READ", READ + ("funding_30",))
    with pytest.raises(ValueError, match="written twice"):
        tm.read_names()
    monkeypatch.setattr(tm, "READ", READ[:-1] + (READ[0],))
    with pytest.raises(ValueError, match="written twice"):
        tm.read_names()


@pytest.mark.parametrize("hole", [False, True])
def test_the_cell_is_the_maps_seven_day_all_weeks_cell_and_nothing_else(hole):
    market, _ = _world(end=WORLD_SPAN[1])          # the map's grid takes a market cut at the span's last day
    monthly = _monthly(market)
    if hole:                                       # a member that stops trading for six weeks: no return, not ranked
        gone = sorted(monthly[date(2022, 3, 1)])[4]
        for day in [d for d in market.bars[gone] if date(2022, 3, 10) <= d <= date(2022, 4, 20)]:
            del market.bars[gone][day]
    registry, controls = lab.variables(), lab.controls()
    names = {**{n: registry[n] for n in READ}, **{n: controls[n] for n in ("control_week_03", "control_fixed_05")}}
    mine = tm.cells(market, names, monthly, WORLD_SPAN)
    assert tm.real_cells(market, names, monthly, WORLD_SPAN) == mine, "the real variables' cells are this cell, on the whole span"
    theirs = lab.grid(market, names, WORLD_SPAN,
                      members={"top10": lambda day: monthly.get(date(day.year, day.month, 1), ())})
    whole = {c["variable"]: c for c in theirs["cells"] if c["horizon_days"] == 7 and c["scenario"] == "all"}
    assert len(whole) >= 26, "the toy world feeds the registered readings"
    shown = 0
    for name in names:
        cell, summary = mine[name], theirs["variables"][f"{name}|top10"]
        for key in ("mean_names_ranked", "share_of_decisions_ranked", "rank_persistence"):
            assert cell[key] == summary[key], (name, key)
        if name not in whole:
            assert cell["too_few"] and cell["decisions"] == 0, name
            continue
        for key in ("decisions", "spells", "too_few", "mean_rank_correlation", "t", "positive_share", "group", "tier"):
            assert cell[key] == whole[name][key], (name, key)
        shown += not cell["too_few"]
        assert "tercile_spread_bps" not in cell and "spread_t" not in cell, "no one-variable book's return"
        assert (cell["horizon_days"], cell["scenario"]) == (7, "all")
    assert shown >= 26
    assert (mine["control_fixed_05"]["mean_names_ranked"] < 10.0) == hole, "the hole is a week with nine names"
    assert mine["illiquidity_30"]["rank_persistence"] > 0.5 > abs(mine["control_week_03"]["rank_persistence"])
    assert mine["control_fixed_05"]["rank_persistence"] == 1.0, "a value fixed per coin keeps its ranks"


def test_the_cell_reads_the_months_ten_only_and_a_week_under_eight_names_is_not_ranked():
    market, names = _world()
    market.bars["ZZZUSDT"] = {d: xsb.Bar(open=b.open, close=b.close, quote_volume=1.0, high=b.high, low=b.low)
                              for d, b in market.bars["BTCUSDT"].items()}       # never among the ten
    market.funding["ZZZUSDT"] = list(market.funding["BTCUSDT"])
    monthly = _monthly(market)
    outside = {*names, "ZZZUSDT"} - {s for members in monthly.values() for s in members}
    assert "ZZZUSDT" in outside, "the toy world holds a coin the ten never include"
    seen = []

    def read(m, symbol, day):
        seen.append(symbol)
        return float((sum(map(ord, symbol)) * 31 + day.toordinal() * (17 + len(symbol))) % 97) + ord(symbol[1]) / 1000

    cell = tm.cells(market, {"x": ("test", read)}, monthly, WORLD_SPAN)["x"]
    assert seen and not set(seen) & outside and cell["mean_names_ranked"] == 10.0
    three_missing = {"x": ("test", lambda m, s, d: None if s in sorted(monthly[date(d.year, d.month, 1)])[:3] else read(m, s, d))}
    thin = tm.cells(market, three_missing, monthly, WORLD_SPAN)["x"]
    assert thin["too_few"] and thin["decisions"] == 0 and thin["share_of_decisions_ranked"] == 0.0, "seven names: not ranked"
    two_missing = {"x": ("test", lambda m, s, d: None if s in sorted(monthly[date(d.year, d.month, 1)])[:2] else read(m, s, d))}
    eight = tm.cells(market, two_missing, monthly, WORLD_SPAN)["x"]
    assert not eight["too_few"] and (eight["mean_names_ranked"], eight["share_of_decisions_ranked"]) == (8.0, 1.0), "eight names: ranked"
    gone = sorted(monthly[date(2022, 3, 1)])[4]
    for day in [d for d in market.bars[gone] if date(2022, 3, 10) <= d <= date(2022, 4, 20)]:
        del market.bars[gone][day]
    weeks = lab.decisions(WORLD_SPAN, 7)
    lost = sum(1 for d in weeks if gone in monthly[date(d.year, d.month, 1)] and lab.forward_return(market, gone, d, 7) is None)
    assert lost >= 5, "the toy world drops a member's return for some weeks"
    fewer = tm.cells(market, {"x": ("test", read)}, monthly, WORLD_SPAN)["x"]
    assert fewer["mean_names_ranked"] == round((10 * len(weeks) - lost) / len(weeks), 1) < 10.0, "a member without a return is not ranked"


def test_the_coverage_door_is_the_frames_count_and_line_and_exactly_ninety_passes():
    market, _ = _world()
    monthly = _monthly(market)
    first = {month: sorted(members)[0] for month, members in monthly.items() if members}

    def nine_of_ten(m, s, d):
        return None if s == first[date(d.year, d.month, 1)] else 1.0

    def one_cell_fewer(m, s, d):
        return None if d == date(2022, 3, 6) and s == sorted(monthly[date(2022, 3, 1)])[1] else nine_of_ten(m, s, d)

    names = {"whole": ("t", lambda m, s, d: 1.0), "nine": ("t", nine_of_ten), "fewer": ("t", one_cell_fewer)}
    got = tm.coverage(market, names, monthly, WORLD_SPAN)
    assert got["nine"] == tp.coverage(market, monthly, [nine_of_ten], WORLD_SPAN), "the frame's own count"
    year = got["nine"]["years"]["2022"]
    assert year["cells"] % 10 == 0 and year["filled"] * 10 == year["cells"] * 9, "exactly the line"
    assert got["whole"]["passes"] and got["nine"]["passes"], "a year that fills exactly ninety percent passes"
    assert date(2022, 3, 6) in [day for day, _ in tp.decisions(monthly, WORLD_SPAN)]
    assert got["fewer"]["years"]["2022"]["filled"] == year["filled"] - 1 and not got["fewer"]["passes"]


def test_the_run_filters_then_reads_the_controls_then_only_the_kept_variables(monkeypatch):
    market, _ = _world()
    monthly = _monthly(market)
    registry, controls = lab.variables(), lab.controls()
    names = {"illiquidity_30": registry["illiquidity_30"], "gone": ("t", lambda m, s, d: None),
             "spread_30": registry["spread_30"]}
    calls = []
    cells, real_cells = tm.cells, tm.real_cells

    def spy_cells(market_, names_, monthly_, span_):
        calls.append(("cells", tuple(names_)))
        return cells(market_, names_, monthly_, span_)

    def spy_real(market_, names_, monthly_, span_):
        calls.append(("real", tuple(names_)))
        return real_cells(market_, names_, monthly_, span_)

    monkeypatch.setattr(tm, "cells", spy_cells)
    monkeypatch.setattr(tm, "real_cells", spy_real)
    out = tm.run(market, monthly, WORLD_SPAN, names=names, controls=controls)
    kinds = [kind for kind, _ in calls]
    assert kinds == ["cells", "real", "cells"], "the controls, then the one call that builds a real variable's cell"
    assert calls[0][1] == tuple(controls) and calls[1][1] == ("illiquidity_30", "spread_30") == calls[2][1]
    assert out["doors"]["coverage"]["filtered"] == ["gone"] and out["doors"]["coverage"]["kept"] == ["illiquidity_30", "spread_30"]
    assert [c["variable"] for c in out["cells"]] == ["illiquidity_30", "spread_30"] and out["reads_real_variables"] is True
    assert out["outcome"] in ("LEADS", "NO_LEAD") and out["stopped_at"] is None
    assert out["line"]["largest_abs_t"] == out["controls"]["line_set_by"]["t"].__abs__()
    assert out["controls"]["shown"] == out["controls"]["cells"] == 124
    assert out["leads"] == lab.candidates({"cells": out["cells"], "variables": {
        f"{c['variable']}|top10": {"rank_persistence": c["rank_persistence"]} for c in out["cells"]}},
        lab.chance(list(cells(market, controls, monthly, WORLD_SPAN).values())), cap=None)


def test_a_stopping_door_means_no_real_variable_is_read(monkeypatch):
    market, _ = _world()
    monthly = _monthly(market)
    registry, controls = lab.variables(), lab.controls()
    monkeypatch.setattr(tm, "real_cells", lambda *a, **k: pytest.fail("a real variable was read past a stopping door"))
    flat = {**controls, "control_week_00": ("control", lambda m, s, d: 1.0)}        # no spread: no rank correlation, no t
    out = tm.run(market, monthly, WORLD_SPAN, names={"illiquidity_30": registry["illiquidity_30"]}, controls=flat)
    assert (out["outcome"], out["stopped_at"], out["reads_real_variables"]) == ("STOPPED", "controls", False)
    assert out["controls"]["shown"] == 123 and "cells" not in out and "leads" not in out and "line" not in out
    monkeypatch.setattr(tm, "cells", lambda *a, **k: pytest.fail("nothing is read when every variable is filtered"))
    out = tm.run(market, monthly, WORLD_SPAN, names={"gone": ("t", lambda m, s, d: None)}, controls=controls)
    assert (out["outcome"], out["stopped_at"], out["reads_real_variables"]) == ("STOPPED", "coverage", False)
    assert out["doors"]["coverage"]["filtered"] == ["gone"] and "controls" not in out and "cells" not in out


def test_the_lead_rule_is_the_records_above_the_largest_control_and_steady_with_no_cap(monkeypatch):
    market, _ = _world()
    monthly = _monthly(market)
    control_cells = {"control_fixed_00": _cell("control_fixed_00", -4.0), "control_week_00": _cell("control_week_00", 2.0),
                     "control_week_01": _cell("control_week_01", 1.0)}
    real = {"over": _cell("over", 4.01), "equal": _cell("equal", 4.0), "under_line": _cell("under_line", 3.99),
            "negative": _cell("negative", -9.0), "unsteady": _cell("unsteady", 6.0, steady=0.49),
            "just_steady": _cell("just_steady", 5.0, steady=0.5), "no_steadiness": _cell("no_steadiness", 7.0, steady=None),
            "fifth": _cell("fifth", 4.5)}
    monkeypatch.setattr(tm, "cells", lambda market_, names_, monthly_, span_: control_cells)
    monkeypatch.setattr(tm, "real_cells", lambda market_, names_, monthly_, span_: {n: real[n] for n in names_})
    passes = {"passes": True, "years": {}}
    monkeypatch.setattr(tm, "coverage", lambda market_, names_, monthly_, span_: {n: passes for n in names_})
    out = tm.run(market, monthly, WORLD_SPAN, names={n: ("x", None) for n in real}, controls={n: ("control", None) for n in control_cells})
    assert out["line"]["largest_abs_t"] == 4.0 and out["controls"]["line_set_by"]["variable"] == "control_fixed_00"
    kinds = out["controls"]["kinds"]
    assert kinds["week"]["sd_of_mean_rank_correlation"] == 0.0071 and kinds["fixed"]["sd_of_mean_rank_correlation"] is None
    assert (kinds["week"]["largest_abs_t"], kinds["fixed"]["largest_abs_t"], kinds["week"]["cells"]) == (2.0, 4.0, 2)
    assert kinds["fixed"]["largest_abs_mean_rank_correlation"] == 0.04 and out["controls"]["line_set_by"]["mean_rank_correlation"] == -0.04
    assert [c["variable"] for c in out["leads"]["leads"]] == ["negative", "just_steady", "fifth", "over"], "largest |t| first, all listed"
    assert out["leads"]["met_the_rule"] == 4 and out["leads"]["cap"] is None and out["outcome"] == "LEADS"
    monkeypatch.setattr(tm, "real_cells", lambda market_, names_, monthly_, span_: {n: real[n] for n in ("equal", "unsteady")})
    quiet = tm.run(market, monthly, WORLD_SPAN, names={n: ("x", None) for n in ("equal", "unsteady")},
                   controls={n: ("control", None) for n in control_cells})
    assert quiet["outcome"] == "NO_LEAD" and quiet["leads"]["met_the_rule"] == 0 and quiet["reads_real_variables"] is True


def test_a_planted_slow_variable_is_a_lead_and_a_random_one_is_not_and_the_reading_prints_whole(capsys):
    market, names = _world(drift=0.004)
    monthly = _monthly(market)
    number = {symbol: float(i) for i, symbol in enumerate(names)}
    controls = lab.controls()
    read = {"planted": ("test", lambda m, s, d: number[s]), "against": ("test", lambda m, s, d: -number[s]),
            "a_control_again": controls["control_fixed_07"], "random_weekly": ("test", lab._control("week", 90))}
    out = tm.run(market, monthly, WORLD_SPAN, names=read, controls=controls)
    cells = {c["variable"]: c for c in out["cells"]}
    assert cells["planted"]["mean_rank_correlation"] > 0.5 and cells["planted"]["rank_persistence"] == 1.0
    assert cells["against"]["t"] == -cells["planted"]["t"] and cells["planted"]["t"] > out["line"]["largest_abs_t"]
    assert sorted(c["variable"] for c in out["leads"]["leads"]) == ["against", "planted"] and out["outcome"] == "LEADS"
    assert abs(cells["random_weekly"]["rank_persistence"]) < 0.5, "a value redrawn each week does not keep its ranks"
    assert abs(cells["a_control_again"]["t"]) <= out["line"]["largest_abs_t"], "at most the line itself: not above it"
    facts = out["controls"]
    assert facts["kinds"]["week"]["cells"] == facts["kinds"]["fixed"]["cells"] == 62
    assert facts["line_set_by"]["variable"] in controls and abs(facts["line_set_by"]["t"]) == out["line"]["largest_abs_t"]
    assert facts["kinds"]["fixed"]["sd_of_mean_rank_correlation"] > 0 and facts["kinds"]["week"]["sd_of_mean_rank_correlation"] > 0
    assert max(facts["kinds"][k]["largest_abs_t"] for k in ("week", "fixed")) == out["line"]["largest_abs_t"]
    tm._emit(out, market)                         # the whole reading, as the command prints it
    printed = json.loads(capsys.readouterr().out)
    assert printed["outcome"] == "LEADS" and len(printed["cells"]) == 4 and printed["line"] == out["line"]
    assert printed["leads"]["met_the_rule"] == 2 and printed["leads"]["cap"] is None and printed["controls"] == facts
    assert set(printed["doors"]["coverage"]["variables"]["planted"]["years"]) == {"2021", "2022"}
    quiet = tm.run(market, monthly, WORLD_SPAN, names={k: read[k] for k in ("a_control_again", "random_weekly")}, controls=controls)
    tm._emit(quiet, market)
    printed = json.loads(capsys.readouterr().out)
    assert printed["outcome"] == "NO_LEAD" and printed["leads"]["leads"] == [] and len(printed["cells"]) == 2
    assert printed["reads_real_variables"] is True and printed["stopped_at"] is None


def test_the_registered_run_builds_cells_for_the_twenty_eight_and_the_controls_alone(monkeypatch):
    market, _ = _world()
    monthly = _monthly(market)
    asked = []
    cells = tm.cells

    def spy(market_, names_, monthly_, span_):
        asked.append(set(names_))
        return cells(market_, names_, monthly_, span_)

    monkeypatch.setattr(tm, "cells", spy)
    out = tm.run(market, monthly, WORLD_SPAN)
    assert out["registered"] == {"read": list(READ), "controls": 124, "horizon_days": 7, "scenario": "all", "tier": "top10"}
    assert asked[0] == set(lab.controls()) and asked[1] <= set(READ) and len(asked) == 2
    assert asked[1] == set(out["doors"]["coverage"]["kept"]) == {c["variable"] for c in out["cells"]}
    assert set(out["doors"]["coverage"]["kept"]) | set(out["doors"]["coverage"]["filtered"]) == set(READ)
    assert not {c["variable"] for c in out["cells"]} & set(OUT), "no cell of a name the registration keeps out"
    assert {"price_delay_30", "volume_peak_share_30"} <= set(out["doors"]["coverage"]["kept"]), "nine of ten each week: the line"
    assert all("tercile_spread_bps" not in c and "spread_t" not in c for c in out["cells"])


def test_a_series_that_was_not_loaded_is_named_and_the_last_day_looks_at_everything_attached():
    market, _ = _world()
    monthly = _monthly(market)
    names = tm.read_names()
    assert tm.without_values(market, names, monthly, WORLD_SPAN) == []
    market.premium = {}
    assert tm.without_values(market, names, monthly, WORLD_SPAN) == [n for n in READ if n.startswith("premium_")]
    market.hourly_values = {}
    assert set(tm.without_values(market, names, monthly, WORLD_SPAN)) >= {"price_delay_30", "volume_peak_share_30"}
    whole, _ = _world()
    base = tm.last_day(whole)
    assert base == date(2022, 7, 8)
    for attached in ("spot_flow", "premium", "hourly_values"):
        later, _ = _world()
        series = getattr(later, attached)["C00USDT"]
        series[date(2022, 8, 1)] = series[date(2022, 7, 8)]
        assert tm.last_day(later) == date(2022, 8, 1), attached


def test_the_attach_hangs_the_held_coins_premium_and_the_hourly_values_as_the_map_does(monkeypatch, tmp_path):
    market, _ = _world()
    asked = {}

    def premium(cache, symbols, last):
        asked["premium"] = (cache, list(symbols), last)
        return {"C00USDT": {date(2021, 1, 1): 0.1}}

    def hourly(market_, archive, span):
        asked["hourly"] = (archive, span)
        market_.hourly_values = {"C01USDT": {}}
        return market_

    monkeypatch.setattr(lab, "read_premium", premium)
    monkeypatch.setattr(lab, "attach_hourly", hourly)
    got = tm.attach(market, tmp_path, ["C01USDT", "C00USDT", "C01USDT"])
    assert got is market and market.premium == {"C00USDT": {date(2021, 1, 1): 0.1}} and market.hourly_values == {"C01USDT": {}}
    assert asked == {"premium": (tmp_path, ["C00USDT", "C01USDT"], lab.SPAN[1]), "hourly": (tmp_path / "archive", lab.SPAN)}
    counts = tm.inputs(market, {date(2021, 1, 1): ["C00USDT"] * 10, date(2021, 2, 1): []}, ["C00USDT", "C01USDT"])
    assert counts["months_with_ten"] == 1 and counts["coins_ever_held"] == 2 and counts["held_with_premium"] == 1
    assert counts["held_with_hourly"] == 0 and counts["held_with_spot_pair"] == 2 and counts["weekly_decisions"] > 250


def test_the_command_runs_in_the_sandbox_alone_and_stops_or_blocks_before_any_reading(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    members = _members(tmp_path, market)
    assert tm.main(["map"]) == tm.EXIT_USAGE and "needs --members" in capsys.readouterr().err
    assert tm.main(["map", "--members", str(tmp_path / "none.json")]) == tm.EXIT_USAGE
    capsys.readouterr()
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    monkeypatch.setattr(lab, "hold_spot_flow", lambda *a, **k: pytest.fail("no market is loaded on the host"))
    assert tm.main(["map", "--members", str(members)]) == tm.EXIT_USAGE, "host: never"
    assert "refused" in capsys.readouterr().err
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(tm, "run", lambda *a, **k: pytest.fail("nothing is read before the doors"))
    monkeypatch.setattr(tm, "attach", lambda market_, cache, held, span=tm.SPAN: market_)
    monkeypatch.setattr(lab, "hold_spot_flow", lambda cache, span: None)
    assert tm.main(["map", "--members", str(members), "--cache", str(tmp_path)]) == tm.EXIT_BLOCKED
    assert capsys.readouterr().out == "", "a piece of the market is missing: not a result"
    monkeypatch.setattr(lab, "hold_spot_flow", lambda cache, span: market)
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    assert tm.main(["map", "--members", str(moved), "--cache", str(tmp_path)]) == tm.EXIT_BLOCKED
    out = json.loads(capsys.readouterr().out)
    assert (out["outcome"], out["stopped_at"], out["reads_real_variables"]) == ("STOPPED", "universe", False)
    assert out["months_that_differ"] > 0 and "cells" not in out and out["inputs"]["coins_ever_held"] == 13
    late, _ = _world()
    late.premium["C00USDT"][date(2025, 1, 1)] = 0.0
    monkeypatch.setattr(lab, "hold_spot_flow", lambda cache, span: late)
    assert tm.main(["map", "--members", str(members), "--cache", str(tmp_path)]) == tm.EXIT_BLOCKED
    out = json.loads(capsys.readouterr().out)
    assert (out["outcome"], out["stopped_at"]) == ("STOPPED", "span") and out["last_day_read"] == "2025-01-01"
    bare, _ = _world()
    bare.premium = {}
    monkeypatch.setattr(lab, "hold_spot_flow", lambda cache, span: bare)
    assert tm.main(["map", "--members", str(members), "--cache", str(tmp_path)]) == tm.EXIT_BLOCKED
    said = capsys.readouterr()
    assert said.out == "" and "premium_30" in said.err and "illiquidity_30" not in said.err, "not loaded: no output, not a result"


def test_the_command_reads_once_through_the_registered_run_and_exits_by_whether_it_read(monkeypatch, capsys, tmp_path):
    market, _ = _world()
    market.bars["ZZZUSDT"] = {d: xsb.Bar(open=b.open, close=b.close, quote_volume=1.0, high=b.high, low=b.low)
                              for d, b in market.bars["BTCUSDT"].items()}       # in the market, never among the ten
    market.funding["ZZZUSDT"] = list(market.funding["BTCUSDT"])
    members = _members(tmp_path, market)
    asked = {}

    def hold(cache, span):
        asked.update(cache=cache, span=span)
        return market

    def attach(market_, cache, held, span=tm.SPAN):
        asked.update(attach=(cache, list(held)))
        return market_

    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(lab, "hold_spot_flow", hold)
    monkeypatch.setattr(lab, "hold", lambda *a, **k: pytest.fail("the spot-flow loader is the one that is called"))
    monkeypatch.setattr(tm, "attach", attach)
    code = tm.main(["map", "--members", str(members), "--cache", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    held = sorted({s for m in td.monthly_top10(market).values() for s in m})
    assert asked == {"cache": tmp_path, "span": lab.SPAN, "attach": (tmp_path, held)}
    assert "ZZZUSDT" in market.bars and "ZZZUSDT" not in held and len(held) == 13, "only the coins the universe ever holds"
    assert out["spec"] == "TOP10_MAP_V0.1" and out["command"] == "map" and out["span"] == ["2020-01-01", "2024-12-31"]
    assert (out["outcome"], out["stopped_at"]) == ("STOPPED", "coverage") and code == tm.EXIT_BLOCKED, "the toy world has no 2020, 2023 or 2024"
    assert out["reads_real_variables"] is False and "cells" not in out and out["doors"]["coverage"]["kept"] == []
    assert set(out["doors"]["coverage"]["filtered"]) == set(READ) and out["inputs"]["held_with_premium"] == 13
    assert set(out["doors"]["coverage"]["variables"]["illiquidity_30"]["years"]) == {"2020", "2021", "2022", "2023", "2024"}
    seen = {}

    def run(market_, monthly_):
        seen.update(market=market_, months=len(monthly_))
        return {"outcome": "NO_LEAD", "reads_real_variables": True, "cells": []}

    monkeypatch.setattr(tm, "run", run)
    assert tm.main(["map", "--members", str(members), "--cache", str(tmp_path)]) == tm.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert seen["market"] is market and out["outcome"] == "NO_LEAD" and out["last_day_read"] == "2022-07-08"
    monkeypatch.setattr(tm, "run", lambda market_, monthly_: {"outcome": "LEADS", "reads_real_variables": True})
    assert tm.main(["map", "--members", str(members), "--cache", str(tmp_path)]) == tm.EXIT_OK, "a lead is a reading, not a failure"
    capsys.readouterr()
    monkeypatch.setattr(tm, "run", lambda market_, monthly_: {"outcome": "STOPPED", "reads_real_variables": False})
    assert tm.main(["map", "--members", str(members), "--cache", str(tmp_path)]) == tm.EXIT_BLOCKED
