"""The top-10 door (STRATEGY_DISCOVERY_LOOP_V0.1 sections 214 - 215): a tool round over random and planted variables."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta

import pytest

from scripts.research import cross_section_basket as xsb
from scripts.research import strategy_ladder as sl
from scripts.research import top10_door as td

WORLD_SPAN = (date(2021, 7, 1), date(2022, 6, 30))
SUNDAY = date(2021, 9, 5)


def _stamp(day: date) -> int:
    return int((day - date(1970, 1, 1)).total_seconds() * 1000) + 3600 * 1000


def _world(*, coins: int = 12, wild: tuple[str, ...] = (), rate: dict[str, float] | None = None):
    """Bitcoin and ``coins`` others from 2021-01, each on its own cycle, volume falling with the index: the top ten
    are Bitcoin and the first nine. ``wild`` coins jump 60% on the 1st and 15th of each month (so every 30-day lookback
    holds one); ``rate`` is a daily funding."""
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


def test_the_tiers_minimums_are_its_own_and_a_recorded_book_is_built_as_before():
    assert (sl.lab.MIN_NAMES, sl.MIN_SIDE, sl.NAME_CAP) == (8, 4, 0.10), "the shared constants are not this round's to move"
    assert (td.T10_MIN_NAMES, td.T10_MIN_SIDE) == (6, 3)
    seven = {f"N{i}USDT": float(i) for i in range(7)}
    vols, betas = dict.fromkeys(seven, 0.5), dict.fromkeys(seven, 1.0)
    assert sl.risk_weights(seven, vols, betas, long_high=True) == {}, "seven names: the recorded book does not rank them"
    small = sl.risk_weights(seven, vols, betas, long_high=True, min_names=td.T10_MIN_NAMES, min_side=td.T10_MIN_SIDE)
    longs = [w for s, w in small.items() if w > 0 and s != sl.HEDGE]
    shorts = [w for s, w in small.items() if w < 0 and s != sl.HEDGE]
    assert len(longs) == len(shorts) == 3 and longs == pytest.approx([1 / 3] * 3), "under ten a side: equal shares"
    eight = {f"N{i}USDT": float(i) for i in range(8)}
    vols8, betas8 = dict.fromkeys(eight, 0.5), dict.fromkeys(eight, 1.0)
    paid = {s: (0.01 if s == "N7USDT" else 0.0) for s in eight}                      # the top long would pay funding away
    assert sl.risk_weights(eight, vols8, betas8, long_high=True, funding=paid) == {}, "three left on a side of four: flat as recorded"
    assert sl.risk_weights(eight, vols8, betas8, long_high=True, funding=paid, min_side=td.T10_MIN_SIDE), "this tier's minimum lets it stand"
    assert sl.risk_weights(eight, vols8, betas8, long_high=True) == sl.risk_weights(
        eight, vols8, betas8, long_high=True, min_names=sl.lab.MIN_NAMES, min_side=sl.MIN_SIDE), "left out, the minimums are the shared ones"


def test_the_three_forms_drop_the_tail_out_and_then_the_funding_filter():
    assert td.FORMS == ("L9T", "L9", "L8"), "the order is registered: the recorded path first"
    market, names = _world(coins=9, wild=("C00USDT",), rate={"C08USDT": 0.002})        # C08 would pay 1.4% a week as a long
    members = names[:10]
    forms = {form: td.book(form, _by_index, lambda _day: 1)(market, members, SUNDAY, "x") for form in td.FORMS}
    assert forms["L9T"] and "C00USDT" not in forms["L9T"] and "C08USDT" not in forms["L9T"], "tail-out: the wild coin and the hottest funding"
    assert forms["L9"]["C00USDT"] < 0, "without tail-out the wild coin is held on the side it ranks"
    assert "C08USDT" not in forms["L9"], "the funding filter still leaves out a long that pays"
    assert forms["L8"]["C08USDT"] > 0, "without the funding filter it is held"
    alts = [w for s, w in forms["L8"].items() if w > 0 and s != sl.HEDGE]
    assert alts == pytest.approx([alts[0]] * len(alts)), "equal shares inside a side"
    with pytest.raises(ValueError):
        td.book("L1", _by_index, lambda _day: 1)


def test_the_universe_is_each_months_ten_and_a_short_month_has_no_book():
    market, names = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    assert monthly[date(2021, 9, 1)] == names[:10], "Bitcoin and the nine largest others, by trailing volume"
    assert td.monthly_top10(_world(coins=8)[0], WORLD_SPAN)[date(2021, 9, 1)] == [], "nine eligible coins: no book that month"
    recorded = {m.isoformat(): list(members) for m, members in monthly.items()}
    assert td.members_differ(monthly, recorded) == []
    recorded["2021-10-01"] = names[:9] + ["C11USDT"]
    assert td.members_differ(monthly, recorded) == ["2021-10-01"], "one name off is a different universe"
    short = {**monthly, date(2021, 8, 1): []}
    assert td.members_differ(short, {**recorded, "2021-08-01": names[:3], "2021-10-01": names[:10]}) == [], "a month under ten on both sides is no book on both"
    assert td.members_differ(short, {**recorded, "2021-10-01": names[:10]}) == ["2021-08-01"], "a recorded ten the code does not build"


def test_the_planted_variable_leans_on_next_weeks_ranks_and_its_noise_is_fixed_or_redrawn():
    market, names = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    members = monthly[date(2021, 9, 1)]
    week = SUNDAY + timedelta(days=7)
    fixed, weekly = td.planted(monthly, 0.0, 7, "fixed"), td.planted(monthly, 0.0, 7, "week")
    assert fixed(market, members[1], SUNDAY) == fixed(market, members[1], week), "size 0, fixed: one value per coin"
    assert weekly(market, members[1], SUNDAY) != weekly(market, members[1], week), "size 0, weekly: a new draw each week"
    assert weekly(market, members[1], SUNDAY) == weekly(market, members[1], SUNDAY), "and one draw per coin and day"
    assert fixed(market, members[1], SUNDAY) != td.planted(monthly, 0.0, 8, "fixed")(market, members[1], SUNDAY), "seeded"
    forward = {s: sl.lab.forward_return(market, s, SUNDAY, 7) for s in members}
    for kind in td.KINDS:
        full = td.planted(monthly, 1.0, 7, kind)
        assert sorted(members, key=lambda s: full(market, s, SUNDAY)) == sorted(members, key=forward.get), "size 1: next week's ranks"
        assert full(market, names[11], SUNDAY) == pytest.approx(0.0), "not a member that month: no lean"
        assert full(market, members[1], date(2019, 1, 6)) is None, "no bar, no value"
    with pytest.raises(ValueError):
        td.planted(monthly, 0.1, 0, "monthly")


def test_the_null_is_this_rounds_own_six_hundred():
    variables = td.null_variables()
    assert len(variables) == td.NULLS == 600
    assert sum(n.startswith("t10_week_") for n in variables) == sum(n.startswith("t10_fixed_") for n in variables) == 300
    market, names = _world()
    ours = variables["t10_fixed_000"](market, names[1], SUNDAY)
    assert ours != sl.null_variables()["null_fixed_000"][1](market, names[1], SUNDAY), "not a stored sweep's book"
    assert ours == variables["t10_fixed_000"](market, names[1], SUNDAY + timedelta(days=7)), "fixed per coin"
    assert variables["t10_week_000"](market, names[1], SUNDAY) != variables["t10_week_000"](market, names[1], SUNDAY + timedelta(days=7))


def test_standing_counts_the_weeks_the_book_holds_and_why_it_is_flat():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    quiet = td.standing(market, monthly, "L8", _by_index, WORLD_SPAN)
    sundays = sum(1 for k in range((WORLD_SPAN[1] - WORLD_SPAN[0]).days) if (WORLD_SPAN[0] + timedelta(days=k)).weekday() == 6)
    assert sum(y["decisions"] for y in quiet["years"].values()) == sundays, "every Sunday of a month with ten members"
    assert all(y["stood"] == y["decisions"] and y["share"] == 1.0 for y in quiet["years"].values())
    assert all(y["names"] == {"10": y["stood"]} for y in quiet["years"].values()), "how many names the standing book ranks"
    assert quiet["passes"] is False, "the registered years are 2021 - 2024: a world without them cannot pass"
    rough, _ = _world(wild=tuple(f"C{i:02d}USDT" for i in range(5)))
    tail = td.standing(rough, td.monthly_top10(rough, WORLD_SPAN), "L9T", _by_index, WORLD_SPAN)
    assert all(y["stood"] == 0 and y["flat_names"] == y["decisions"] for y in tail["years"].values()), "five wild of ten: under six names"
    paying, _ = _world(rate={f"C{i:02d}USDT": 0.002 for i in range(5, 9)})
    side = td.standing(paying, td.monthly_top10(paying, WORLD_SPAN), "L9", _by_index, WORLD_SPAN)
    assert all(y["stood"] == 0 and y["flat_side"] == y["decisions"] for y in side["years"].values()), "the longs all pay: a side under three"


def test_the_first_form_that_stands_is_chosen_and_the_later_ones_are_not_counted(monkeypatch):
    asked = []

    def fake(market, monthly, form, read, span=td.SPAN):
        asked.append(form)
        return {"years": {}, "passes": form == "L9"}

    monkeypatch.setattr(td, "standing", fake)
    assert td.choose_form(None, {}, _by_index)["form"] == "L9" and asked == ["L9T", "L9"]
    monkeypatch.setattr(td, "standing", lambda *a, **k: {"years": {}, "passes": False})
    out = td.choose_form(None, {}, _by_index)
    assert out["form"] is None and list(out["forms"]) == list(td.FORMS), "no form stands: nothing is measured"


def test_one_book_is_the_sweeps_rule_with_the_drawdown_on_total_position():
    market, _ = _world()
    monthly = td.monthly_top10(market, WORLD_SPAN)
    read = td.planted(monthly, 1.0, 3, "fixed")
    row = td.one_book(market, monthly, "L8", read, WORLD_SPAN)
    assert row["long"] == "high" and row["mean_rank_correlation"] > 0.9, "the planted side is found by its own rank correlation"
    assert row["stood_share"] == 1.0 and row["annual_sharpe"] is not None
    sim = sl.simulate_held(market, sl.bs.CADENCE, monthly, start=WORLD_SPAN[0], end=WORLD_SPAN[1],
                           weigher=td.book("L8", read, lambda _day: 1))
    assert row["max_drawdown"] == td.fb.max_drawdown({d: r["net"] / sl.bs.POSITION_TOTAL for d, r in sim["daily"].items()})
    assert row["max_drawdown"] <= 0, "additive levels from a peak that starts at zero"
    low = td.one_book(market, monthly, "L8", lambda m, s, d: -read(m, s, d), WORLD_SPAN)
    assert low["long"] == "low" and low["annual_sharpe"] == pytest.approx(row["annual_sharpe"]), "the same book from the other side"
    assert td.one_book(market, monthly, "L8", read, (date(2021, 7, 1), date(2021, 9, 30))) == {"skipped": "ranked at too few decisions"}


def test_reaching_is_the_three_targets_and_the_null_and_the_lines_are_exact():
    row = {"clears_entry": True, "max_drawdown": -0.2999, "p": 0.049}
    assert td.targets(row) and td.reaches(row)
    assert not td.targets({**row, "max_drawdown": -0.30}), "at the line falls (section 156.2)"
    assert not td.targets({**row, "clears_entry": False}) and not td.targets({**row, "max_drawdown": None})
    assert not td.reaches({**row, "p": 0.05}) and not td.reaches({**row, "p": None})
    assert td.p_value(1.0, [0.5, 1.0, 2.0]) == 3 / 4 and td.p_value(None, [1.0]) is None
    assert (td.REACH_SHARE, td.REACH_SIZE, td.P_LINE, td.DRAWDOWN_LINE) == (0.80, 0.10, 0.05, -0.30)


def _null(*, deep: int = 0):
    """Six hundred books: both halves spread evenly over -1 .. 1, so each half has the pooled rate of low p."""
    books = {}
    for kind in ("week", "fixed"):
        for k in range(300):
            books[f"t10_{kind}_{k:03d}"] = {"annual_sharpe": round(-1 + k / 150, 4), "clears_entry": False,
                                             "max_drawdown": -0.5 if k < deep else -0.1, "stood_share": 0.9}
    return {"form": "L9", "books": books}


def _chunks(*, fixed_from: float = 0.08, week_from: float = 0.13, landed: float = 0.9):
    rows = []
    for kind, start in (("fixed", fixed_from), ("week", week_from)):
        for seed in range(td.SEEDS):
            for size in td.SIZES:
                good = size >= start or (size == 0 and seed < 5)
                rows.append({"kind": kind, "seed": seed, "size": size, "long": "high", "mean_rank_correlation": landed * size,
                             "annual_sharpe": 2.0 if good else 0.0, "total_position_annual_pct": 20.0 if good else 0.0,
                             "clears_entry": size >= start, "max_drawdown": -0.1, "cost_pct": 5.0, "stood_share": 0.9,
                             "p": 0.01 if good else 0.5})
    half = len(rows) // 2
    return [{"form": "L9", "rows": rows[:half]}, {"form": "L9", "rows": rows[half:]}]


def test_the_false_alarm_range_is_read_from_the_matching_half_of_the_null():
    null = _null()["books"]
    low, high = td.false_alarm_range(null, "fixed")
    assert low < 5 < high and td.false_alarm_range(null, "week") == (low, high), "the halves are alike here"
    lifted = {n: ({**b, "annual_sharpe": b["annual_sharpe"] - 5} if n.startswith("t10_week_") else b) for n, b in null.items()}
    assert td.false_alarm_range(lifted, "week") == (0, 0), "a half that never beats the pooled null raises no alarm"
    assert td.false_alarm_range(lifted, "fixed")[1] > high, "and the other half raises more"


def test_the_reading_routes_by_the_registered_line_only_when_every_door_passes():
    fixed_only = td.reading(_null(), _chunks())
    assert fixed_only["doors_pass"] and fixed_only["outcome"] == "fixed_noise_only"
    assert fixed_only["kinds"]["fixed"]["bracket"] == {"under": 0.065, "at_or_over": 0.08}
    assert fixed_only["kinds"]["week"]["reaches_line"] is False and fixed_only["kinds"]["week"]["bracket"]["at_or_over"] == 0.13
    assert fixed_only["kinds"]["fixed"]["sizes"]["0"]["p_under_0.05"] == 5 and fixed_only["kinds"]["fixed"]["sizes"]["0"]["reach"] == 0
    assert td.reading(_null(), _chunks(week_from=0.10))["outcome"] == "weekly_noise_reaches"
    assert td.reading(_null(), _chunks(fixed_from=0.13))["outcome"] == "neither_reaches"
    missed = td.reading(_null(), _chunks(landed=0.5))
    assert not missed["doors_pass"] and missed["outcome"] is None, "the plant did not take: nothing is routed"
    assert "null" not in missed and "form_binds_on_drawdown" not in missed, "a refused reading carries the doors only"
    assert set(missed["kinds"]["fixed"]) == {"false_alarms", "false_alarms_range", "false_alarms_within", "plant_took", "took"}
    assert set(missed["kinds"]["fixed"]["took"]["0.2"]) == {"median_rank_correlation", "long_high"}, "no reach, no return"
    assert td.reading(_null(deep=200), _chunks())["form_binds_on_drawdown"], "two thirds of the null past the drawdown line"
    assert not fixed_only["form_binds_on_drawdown"] and fixed_only["null"]["past_drawdown_line"] == 0
    chunks = _chunks()
    with pytest.raises(ValueError):
        td.reading(_null(), [chunks[0]])
    with pytest.raises(ValueError):
        td.reading(_null(), [chunks[0], {**chunks[1], "form": "L8"}])
    with pytest.raises(ValueError):
        td.reading({"form": "L9", "books": {}}, chunks)


def test_a_seed_whose_entry_clears_but_whose_drawdown_does_not_is_not_a_reach():
    chunks = _chunks()
    for chunk in chunks:
        for row in chunk["rows"]:
            if row["kind"] == "fixed":
                row["max_drawdown"] = -0.31
    out = td.reading(_null(), chunks)
    assert out["kinds"]["fixed"]["sizes"]["0.2"] == {**out["kinds"]["fixed"]["sizes"]["0.2"], "reach": 0, "targets": 0, "entry_but_drawdown": 100}
    assert out["kinds"]["fixed"]["bracket"]["at_or_over"] is None and out["outcome"] == "neither_reaches"


def test_a_plant_run_counts_nothing_unless_the_stored_null_builds_again(monkeypatch):
    stored = _null()["books"]
    monkeypatch.setattr(td, "null_check", lambda *a, **k: ["t10_week_000"])
    assert "refused" in td.plant_run(None, {}, "L9", stored, "fixed", range(0, 1))
    monkeypatch.setattr(td, "null_check", lambda *a, **k: [])
    monkeypatch.setattr(td, "one_book", lambda *a, **k: {"annual_sharpe": 5.0, "clears_entry": True, "max_drawdown": -0.1})
    out = td.plant_run(None, {}, "L9", stored, "week", range(3, 5))
    assert len(out["rows"]) == 2 * len(td.SIZES) and {r["seed"] for r in out["rows"]} == {3, 4}
    assert all(r["kind"] == "week" and r["p"] == 1 / 601 for r in out["rows"]) and out["form"] == "L9"
    with pytest.raises(ValueError):
        td.plant_run(None, {}, "L9", stored, "week", range(99, 101))


def test_the_null_check_rebuilds_five_books_of_each_kind(monkeypatch):
    built = []

    def fake(market, monthly, form, read, span=td.SPAN):
        built.append(read)
        return {"annual_sharpe": 0.25}

    monkeypatch.setattr(td, "one_book", fake)
    names = [f"t10_{kind}_{k:03d}" for kind in ("week", "fixed") for k in range(td.NULL_CHECK)]
    assert td.null_check(None, {}, "L9", {n: {"annual_sharpe": 0.25} for n in names}) == [] and len(built) == 10
    assert td.null_check(None, {}, "L9", {n: {"annual_sharpe": 0.26 if n == names[3] else 0.25} for n in names}) == [names[3]]


def test_the_commands_refuse_what_they_cannot_read(monkeypatch, capsys, tmp_path):
    assert td.main(["reading"]) == td.EXIT_USAGE, "no files"
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: False)
    assert td.main(["counts", "--members", str(tmp_path / "x.json")]) == td.EXIT_USAGE, "host: never"
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(td.lab, "hold", lambda *a, **k: pytest.fail("no market is loaded for a refused command"))
    assert td.main(["counts"]) == td.EXIT_USAGE and td.main(["null"]) == td.EXIT_USAGE and td.main(["plant"]) == td.EXIT_USAGE
    stopped = tmp_path / "counts.json"
    stopped.write_text(json.dumps({"form": None}), encoding="utf-8")
    assert td.main(["null", "--counts", str(stopped)]) == td.EXIT_USAGE, "counts named no form"
    thin = tmp_path / "null.json"
    thin.write_text(json.dumps({"form": "L9", "books": {"t10_week_000": {"annual_sharpe": 0.1}}}), encoding="utf-8")
    assert td.main(["plant", "--null", str(thin), "--kind", "week", "--seeds", "0:25"]) == td.EXIT_USAGE, "not the six hundred"
    assert td.main(["plant", "--null", str(thin), "--kind", "week", "--seeds", "90:120"]) == td.EXIT_USAGE
    assert td.main(["counts", "--members", str(tmp_path / "missing.json")]) == td.EXIT_USAGE
    assert "refused" in capsys.readouterr().err


def test_the_four_commands_run_end_to_end_and_each_output_feeds_the_next(monkeypatch, capsys, tmp_path):
    """A small world through ``main``: counts -> null -> two planted chunks -> reading. Only sizes are real here."""
    market, _ = _world()
    names = [f"t10_{kind}_{k:03d}" for kind in ("week", "fixed") for k in range(6)]
    small = {n: sl.lab._control(n.split("_")[1], 9000 + int(n[-3:])) for n in names}
    monkeypatch.setattr(xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(td.lab, "hold", lambda cache, attach=False: market)
    monkeypatch.setattr(td, "STAND_YEARS", (2021, 2022))
    monkeypatch.setattr(td, "SEEDS", 2)
    monkeypatch.setattr(td, "NULLS", len(names))
    monkeypatch.setattr(td, "null_variables", lambda count=None: small)

    def run(*argv, to):
        code = td.main(list(argv))
        out = capsys.readouterr().out
        (tmp_path / to).write_text(out, encoding="utf-8")
        return code, json.loads(out)

    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in td.monthly_top10(market).items()}}), encoding="utf-8")
    code, counts = run("counts", "--members", str(members), to="counts.json")
    assert code == td.EXIT_OK and counts["members_differ"] == [] and counts["form"] == "L9T", "a quiet world stands in the first form"
    assert list(counts["forms"]) == ["L9T"] and counts["forms"]["L9T"]["years"]["2021"]["share"] == 1.0
    code, null = run("null", "--counts", str(tmp_path / "counts.json"), to="null.json")
    assert code == td.EXIT_OK and null["form"] == "L9T" and set(null["books"]) == set(names)
    assert all(b["annual_sharpe"] is not None and b["max_drawdown"] <= 0 and 0.9 < b["stood_share"] <= 1.0 for b in null["books"].values())
    records = []
    for kind in td.KINDS:
        code, chunk = run("plant", "--null", str(tmp_path / "null.json"), "--kind", kind, "--seeds", "0:2", to=f"{kind}.json")
        assert code == td.EXIT_OK and len(chunk["rows"]) == 2 * len(td.SIZES) and chunk["null_checked"] == 10
        assert all(r["p"] is not None and r["kind"] == kind for r in chunk["rows"])
        records.append(str(tmp_path / f"{kind}.json"))
    code, read = run("reading", "--null", str(tmp_path / "null.json"), "--records", ",".join(records), to="reading.json")
    assert code in (td.EXIT_OK, td.EXIT_BLOCKED) and set(read["kinds"]) == set(td.KINDS)
    rows = read["kinds"]["fixed"]["sizes" if read["doors_pass"] else "took"]
    assert rows["0.2"]["median_rank_correlation"] > 0.1, "the planted size shows in the rank correlation"
    assert code == (td.EXIT_OK if read["doors_pass"] else td.EXIT_BLOCKED) and ("null" in read) == read["doors_pass"]
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps({"top10": {"2021-09-01": ["X"] * 10}}), encoding="utf-8")
    code, stopped = run("counts", "--members", str(moved), to="stopped.json")
    assert code == td.EXIT_BLOCKED and stopped["form"] is None and "forms" not in stopped, "another universe: nothing is counted"
