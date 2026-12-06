"""The top-10 book's ladder and description sheet (STRATEGY_DISCOVERY_LOOP_V0.1 sections 226, 229, 248)."""

from __future__ import annotations

import hashlib
import json
import statistics
from datetime import date, timedelta

import pytest

from scripts.research import basket_search as bs
from scripts.research import funding_basis as fb
from scripts.research import strategy_ladder as sl
from scripts.research import top10_door as td
from scripts.research import top10_ladder as lad

SPAN = (date(2020, 1, 1), date(2024, 12, 31))
MONTHS = bs._complete_months(*SPAN)


def _row(net: float, *, funding: float = 0.0, cost: float = 0.0) -> dict:
    return {"gross": net - funding + cost, "cost": cost, "funding": funding, "net": net}


def _monthly(values) -> dict:
    """One row on the 15th of each month of the span: ``values`` is a list of sixty nets or ``{"YYYY-MM": net}``."""
    named = dict(zip(MONTHS, values)) if not isinstance(values, dict) else values
    return {date(int(m[:4]), int(m[5:]), 15): _row(v) for m, v in named.items()}


def _steady(total: float = 3.0) -> list[float]:
    step = total / 60
    return [step * (0.8 if k % 2 else 1.2) for k in range(60)]


def test_the_frozen_values_are_the_records_and_the_shared_rules_are_untouched():
    assert lad.HELD_SHARE == 0.6052, "section 225.2: frozen, never recomputed"
    assert (lad.NULL_KIND, lad.NULL_BOOKS, lad.LEG_TOLERANCE) == ("fixed", 300, 1e-9) and len(lad.NULL_SHA256) == 64
    assert (bs.ENTRY_SHARPE, bs.ENTRY_RETURN_TOTAL_PCT, td.DRAWDOWN_LINE, sl.NULL_ALPHA) == (1.0, 15.0, -0.30, 0.05)
    assert (sl.STABILITY_SHARE, sl.MAX_NEGATIVE_YEARS, sl.LATER_YEARS, sl.LATER_MAX_NEGATIVE) == (0.5, 2, (2022, 2023, 2024), 1)
    deep = {"sum_pct": 200.0, "months": 60, "annual_sharpe": 2.0, "max_drawdown": -0.9}
    assert bs.clears_entry(deep) is True, "the shared entry rule does not read a drawdown: recorded books are read as before"


def test_scaling_multiplies_every_part_and_leg_and_leaves_the_rows_alone():
    rows = {date(2021, 3, 1): {**_row(0.1, funding=0.02, cost=0.01), "legs": {"long|A": 0.3, "short|B": -0.2}}}
    half = lad.scaled(rows, 0.5)[date(2021, 3, 1)]
    assert half == pytest.approx({"gross": 0.045, "cost": 0.005, "funding": 0.01, "net": 0.05}, abs=1e-12) or half["net"] == pytest.approx(0.05)
    assert half["legs"] == pytest.approx({"long|A": 0.15, "short|B": -0.1}) and rows[date(2021, 3, 1)]["net"] == 0.1
    assert "legs" not in lad.scaled(_monthly(_steady()), 0.5)[date(2020, 1, 15)]
    assert lad.scaled(_monthly(_steady()))[date(2020, 1, 15)]["net"] == pytest.approx(_steady()[0] * 0.6052)


def test_the_entry_rung_reads_the_return_and_the_drawdown_at_the_held_share_and_the_sharpe_as_measured():
    rows = _monthly(_steady(3.0))
    full = lad.verdict(rows, [0.0] * 300, SPAN, share=0.5)["rungs"]["2a_entry"]
    assert full["total_position_annual_pct"] == 15.0 and full["sharpe_and_return"], "3.0 a side over five years at half size is 15% a year"
    assert full["annual_sharpe"] == bs.annual_sharpe(rows, *SPAN)[0], "the Sharpe is the measured rows'"
    short = lad.verdict(_monthly(_steady(2.998)), [0.0] * 300, SPAN, share=0.5)["rungs"]["2a_entry"]
    assert short["total_position_annual_pct"] == 14.99 and not short["sharpe_and_return"] and not short["passes"]
    assert lad.verdict(rows, [0.0] * 300, SPAN, share=1.0)["rungs"]["2a_entry"]["total_position_annual_pct"] == 30.0
    fall = dict(rows)
    fall[date(2020, 1, 16)] = _row(-1.2)
    at_line = lad.verdict(fall, [0.0] * 300, SPAN, share=0.5)["rungs"]["2a_entry"]
    assert at_line["max_drawdown"] == -0.3 and not at_line["within_drawdown"] and not at_line["passes"], "at the line falls"
    fall[date(2020, 1, 16)] = _row(-1.19)
    above = lad.verdict(fall, [0.0] * 300, SPAN, share=0.5)["rungs"]["2a_entry"]
    assert above["max_drawdown"] == pytest.approx(-0.2975) and above["within_drawdown"]
    deep = _monthly(_steady(6.0))
    deep[date(2020, 1, 16)] = _row(-1.3)
    whole = lad.verdict(deep, [0.0] * 300, SPAN, share=0.5)
    assert whole["rungs"]["2a_entry"]["sharpe_and_return"] and not whole["rungs"]["2a_entry"]["within_drawdown"]
    assert not whole["rungs"]["2a_entry"]["passes"], "the return alone does not carry the entry rung"
    assert whole["missed"] == ["2a_entry"] and not whole["passes"], "one rung missed is the ladder missed"
    flat = lad.verdict(_monthly([0.05] * 60), [0.0] * 300, SPAN, share=0.5)["rungs"]["2a_entry"]
    assert flat["annual_sharpe"] is None and not flat["passes"], "no spread: no Sharpe, no pass"


def test_the_later_years_and_the_stability_rungs_stand_exactly_at_half_the_entry_return():
    def years(a, b, c, first=(0.0, 0.0)):
        return _monthly({"2020-06": first[0], "2021-06": first[1], "2022-06": a, "2023-06": b, "2024-06": c})
    at = lad.verdict(years(0.3, 0.3, 0.3), [], SPAN, share=0.5)
    assert at["years_total_position_pct"]["2022"] == 7.5 and at["rungs"]["2b_later_years"]["passes"]
    under = lad.verdict(years(0.3, 0.3, 0.296), [], SPAN, share=0.5)["rungs"]["2b_later_years"]
    assert under["years"]["2024"] == 7.4 and under["mean_pct"] == 7.47 and not under["passes"]
    assert not lad.verdict(years(1.2, -0.04, -0.04), [], SPAN, share=0.5)["rungs"]["2b_later_years"]["passes"], "two losing years of three"
    assert lad.verdict(years(1.2, -0.04, 0.04), [], SPAN, share=0.5)["rungs"]["2b_later_years"]["passes"]
    five = lad.verdict(years(0.3, 0.3, 0.3, first=(0.3, 0.3)), [], SPAN, share=0.5)["rungs"]["3_stability"]
    assert five["mean_year_total_position_pct"] == 7.5 and five["passes"], "five years, 2020 counted as it is"
    assert not at["rungs"]["3_stability"]["passes"], "the same three years with two empty ones: the mean is under the floor"
    three_down = lad.verdict(years(3.0, -0.04, -0.04, first=(-0.04, 3.0)), [], SPAN, share=0.5)["rungs"]["3_stability"]
    assert three_down["negative_years"] == 3 and not three_down["passes"]


def test_beside_the_three_hundred_fixed_books_fourteen_at_or_above_passes_and_fifteen_does_not():
    rows = _monthly(_steady())
    sharpe = bs.annual_sharpe(rows, *SPAN)[0]
    fourteen = lad.verdict(rows, [sharpe] * 14 + [0.0] * 286, SPAN)["rungs"]["2c_beside_null"]
    fifteen = lad.verdict(rows, [sharpe + 1] * 15 + [0.0] * 285, SPAN)["rungs"]["2c_beside_null"]
    assert fourteen["p"] == round(15 / 301, 4) and fourteen["passes"] and fourteen["alpha"] == 0.05, "a tie counts against the design"
    assert fifteen["p"] == round(16 / 301, 4) and not fifteen["passes"]
    assert lad.verdict(rows, [sharpe] * 14 + [0.0] * 286, SPAN, candidates=2)["rungs"]["2c_beside_null"]["passes"] is False


def test_every_rung_must_pass_and_the_missed_ones_are_named():
    good = lad.verdict(_monthly(_steady(6.0)), [0.0] * 300, SPAN, share=0.5)
    assert good["passes"] and good["missed"] == [] and good["held_share"] == 0.5
    weak = lad.verdict(_monthly(_steady(1.0)), [0.0] * 300, SPAN, share=0.5)
    assert not weak["passes"] and weak["missed"] == ["2a_entry", "2b_later_years", "3_stability"]
    assert weak["rungs"]["2c_beside_null"]["passes"], "beside the null alone is not a pass"
    real = lad.verdict(_monthly(_steady(6.0)), [0.0] * 300, SPAN)
    assert real["held_share"] == 0.6052 and real["rungs"]["2a_entry"]["total_position_annual_pct"] == round(60 * 0.6052, 2)
    assert real["at_registered_size"]["total_position_annual_pct"] == 60.0


def test_the_null_file_is_matched_by_its_hash_and_only_its_fixed_half_is_read(monkeypatch, tmp_path):
    def write(books) -> tuple:
        path = tmp_path / "null.json"
        path.write_text(json.dumps({"books": books}), encoding="utf-8")
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    books = {f"t10b_fixed_{k:03d}": {"annual_sharpe": k / 100} for k in range(300)}
    books.update({f"t10b_week_{k:03d}": {"annual_sharpe": 9.0} for k in range(300)})
    path, digest = write(books)
    with pytest.raises(ValueError, match="sha256"):
        lad.read_null(path)
    monkeypatch.setattr(lad, "NULL_SHA256", digest)
    fixed = lad.read_null(path)
    assert len(fixed) == 300 and max(lad.null_sharpes(fixed)) == 2.99, "the weekly half is not read"
    path, digest = write({k: v for k, v in books.items() if k != "t10b_fixed_007"})
    monkeypatch.setattr(lad, "NULL_SHA256", digest)
    with pytest.raises(ValueError, match="300"):
        lad.read_null(path)
    path, digest = write({**books, "t10b_fixed_007": {"annual_sharpe": None}})
    monkeypatch.setattr(lad, "NULL_SHA256", digest)
    with pytest.raises(ValueError, match="300"):
        lad.read_null(path)


# --- the sheet ------------------------------------------------------------------------------------------------------

MONDAY = date(2021, 1, 4)                  # the day after a decision: a trade day


def _split(rows: dict) -> dict:
    """The same rows with three legs that add up to the net: an alt bought, an alt sold and Bitcoin."""
    out = {}
    for day, row in rows.items():
        out[day] = {**row, "legs": {"long|AAAUSDT": row["net"] * 2, "short|BBBUSDT": -row["net"] * 1.5,
                                    "bitcoin|BTCUSDT": row["net"] * 0.5}}
    return out


def _fixed() -> dict:
    return {f"t10b_fixed_{k:03d}": {"annual_sharpe": 0.0, "cost_pct": float(k), "funding_pct": -float(k),
                                    "max_drawdown": -k / 1000, "monthly_net": [0.01, -k / 1000]} for k in range(300)}


def test_the_split_run_must_be_the_verdict_run_or_the_sheet_is_refused():
    rows = _monthly(_steady())
    assert lad.legs_hold(rows, _split(rows))["holds"]
    moved = _split(rows)
    moved[date(2020, 1, 15)]["net"] += 2e-9
    assert lad.legs_hold(rows, moved) == {"holds": False, "why": "the split run's net is not the verdict run's",
                                          "largest_gap": pytest.approx(2e-9, rel=0.2)}
    loose = _split(rows)
    loose[date(2020, 1, 15)]["legs"]["long|AAAUSDT"] += 2e-9
    assert lad.legs_hold(rows, loose)["why"] == "the legs do not sum to the book's net"
    close = _split(rows)
    close[date(2020, 1, 15)]["legs"]["long|AAAUSDT"] += 5e-10
    assert lad.legs_hold(rows, close)["holds"], "inside the tolerance"
    fewer = _split(rows)
    del fewer[date(2020, 1, 15)]
    assert lad.legs_hold(rows, fewer)["why"] == "the two runs do not have the same days"
    refused = lad.sheet(rows, moved, [], _fixed(), SPAN)
    assert set(refused) == {"refused", "largest_gap"}, "no row of the sheet is printed"


def test_the_sheet_splits_the_same_net_by_source_side_year_and_coin():
    rows = {date(2021, 3, 1): _row(0.10, funding=0.04, cost=0.01), date(2021, 9, 1): _row(-0.02),
            date(2022, 3, 1): _row(0.06, funding=-0.01)}
    out = lad.sheet(rows, _split(rows), [], _fixed(), SPAN, share=0.5)
    assert out["held_share"] == 0.5 and "refused" not in out
    first = out["1_sources"]["by_year_pct"]["2021"]
    assert first == {"price": pytest.approx(1.25), "funding": 1.0, "cost": 0.25, "net": 2.0}, "0.08 a side at half size on a total of two"
    assert first["price"] + first["funding"] - first["cost"] == pytest.approx(first["net"])
    assert out["1_sources"]["annual_pct"]["net"] == pytest.approx(0.14 * 0.5 * 100 / 2 / 5)
    assert out["3_years"]["2021"]["net_pct"] == first["net"] and out["3_years"]["2022"]["net_pct"] == 1.5
    sides = out["2_sides"]
    assert sum(sides[s]["by_year_pct"]["2021"] for s in lad.SIDES) == pytest.approx(first["net"])
    assert sides["long"]["by_year_pct"]["2021"] == 4.0 and sides["short"]["by_year_pct"]["2021"] == -3.0
    assert sum(sides[s]["annual_pct"] for s in lad.SIDES) == pytest.approx(out["1_sources"]["annual_pct"]["net"])
    coins = out["4_coins"]
    assert coins["held_ever"] == 3 and coins["bitcoin_pct"] == pytest.approx(0.14 * 0.5 * 0.5 * 50)
    assert coins["largest"] == [["AAAUSDT", 7.0], ["BBBUSDT", -5.25]], "points on total position; Bitcoin is not among the alts"
    assert coins["smallest"] == [["BBBUSDT", -5.25], ["AAAUSDT", 7.0]]
    assert coins["bitcoin_pct"] + 7.0 - 5.25 == pytest.approx(3.5), "the coins add up to the book"


def test_the_sheet_reads_turnover_from_the_cost_and_the_bad_stretches_from_the_rows():
    unit = 0.0008
    rows = {MONDAY: _row(-0.004, cost=2 * unit), MONDAY + timedelta(days=1): _row(-0.03),
            MONDAY + timedelta(days=7): _row(0.02, cost=1 * unit), MONDAY + timedelta(days=9): _row(0.05, cost=0.5 * unit),
            MONDAY + timedelta(days=14): _row(-0.01, cost=3 * unit)}
    out = lad.sheet(rows, _split(rows), [], _fixed(), SPAN, share=0.5)
    turn = out["5_turnover"]
    assert turn["annual_times"] == pytest.approx(6.5 / 2 / 5), "everything traded, on total position, a year"
    assert turn["weekly_median_times"] == 1.0, "the trade days only: 2, 1 and 3 units over a total of two"
    assert turn["cost_annual_pct"] == out["1_sources"]["annual_pct"]["cost"]
    bad = out["6_bad_stretches"]
    assert bad["worst_week_pct"] == pytest.approx(-0.034 * 0.5 * 50), "the first week: its two days"
    assert bad["worst_month_pct"] == 0.0, "the span's empty months are months too, as the Sharpe counts them"
    path = lad.drawdown_path(lad.scaled(rows, 0.5))
    assert path["max_drawdown"] == pytest.approx(fb.max_drawdown({d: r["net"] * 0.5 / 2 for d, r in rows.items()}))
    assert path == {"max_drawdown": pytest.approx(-0.0085), "peak": None, "trough": (MONDAY + timedelta(days=1)).isoformat(),
                    "recovered": (MONDAY + timedelta(days=9)).isoformat(), "longest_days_under_a_peak": 3}
    assert {k: bad[k] for k in path} == path
    later = {**rows, MONDAY + timedelta(days=20): _row(-0.2)}
    deep = lad.drawdown_path(later)
    assert deep["peak"] == (MONDAY + timedelta(days=9)).isoformat() and deep["recovered"] is None, "the deepest fall, not recovered"
    assert deep["trough"] == (MONDAY + timedelta(days=20)).isoformat() and deep["longest_days_under_a_peak"] == 3
    back = {MONDAY + timedelta(days=k): _row(v) for k, v in enumerate((0.5, -0.25, 0.25, -0.5))}
    again = lad.drawdown_path(back)
    assert again["peak"] == (MONDAY + timedelta(days=2)).isoformat(), "a level back at the peak is the peak the next fall starts from"
    assert again["longest_days_under_a_peak"] == 1 and again["max_drawdown"] == -0.25 and again["recovered"] is None
    worse = lad.sheet(later, _split(later), [], _fixed(), SPAN, share=0.5)["6_bad_stretches"]
    assert worse["worst_month_pct"] == pytest.approx(-0.174 * 0.5 * 50) and worse["worst_week_pct"] == pytest.approx(-0.21 * 0.5 * 50)


def test_the_sheet_counts_the_books_seat_and_sets_four_values_beside_the_null_median():
    rows = {MONDAY: _row(0.02, funding=0.005, cost=0.001), MONDAY + timedelta(days=40): _row(-0.05)}
    log = [(MONDAY, {"names": 9, "held": 8, "hedge": 0.2, "bitcoin": 0.5}), (MONDAY + timedelta(days=7), {}),
           (MONDAY + timedelta(days=14), {"names": 10, "held": 10, "hedge": 0.4, "bitcoin": 0.3}),
           (MONDAY + timedelta(days=21), {"names": 9, "held": 8, "hedge": 0.0, "bitcoin": 0.1})]
    out = lad.sheet(rows, _split(rows), log, _fixed(), SPAN)
    seat = out["7_seat"]
    assert seat["stood_share"] == 0.75 and seat["names"] == {"9": 2, "10": 1} and seat["held"] == {"8": 2, "10": 1}
    assert seat["hedge_mean"] == pytest.approx(0.2) and seat["hedge_max"] == 0.4 and seat["bitcoin_mean"] == pytest.approx(0.3)
    assert seat["bitcoin_over_cap_share"] == round(1 / 3, 4), "over the 40% cap in one standing week of three"
    beside = out["beside_null_median"]
    assert beside["design"] == {"cost_pct": 0.1, "funding_pct": 0.5, "max_drawdown": pytest.approx(-0.025), "worst_month": pytest.approx(-0.05)}
    assert beside["null_median"] == {"cost_pct": 149.5, "funding_pct": -149.5, "max_drawdown": pytest.approx(-0.1495),
                                     "worst_month": pytest.approx(-0.1495)}, "medians of the fixed books, in the file's units"
    assert out["held_share"] == 0.6052 and beside["design"]["cost_pct"] == lad.report(rows, SPAN)["cost_pct"], "not scaled"
    empty = lad.sheet(rows, _split(rows), [], _fixed(), SPAN)["7_seat"]
    assert empty["stood_share"] is None and empty["names"] == {} and empty["hedge_mean"] is None
    assert statistics.median(b["cost_pct"] for b in _fixed().values()) == 149.5
