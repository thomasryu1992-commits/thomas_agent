from __future__ import annotations

import io
import json
import random
import zipfile
from datetime import date, datetime, timedelta, timezone

import pytest

from scripts.research import carry_timing as ct
from scripts.research import cross_section_basket as xsb
from scripts.research import timing_labels as tl
from scripts.research import trend_book_search as tbs


def _sundays(n, first=date(2021, 1, 3)):
    return [first + timedelta(days=7 * i) for i in range(n)]


def _zip(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    for day, close in rows:
        ms = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)
        buf.write(f"{ms},{close},{close},{close},{close},1,{ms + 86_399_999},1,1,1,1,0\n")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(path.stem + ".csv", buf.getvalue())


def test_the_reader_opens_no_month_after_the_cut_and_keeps_no_bar_after_it(tmp_path):
    folder = tmp_path / "BTCUSDT"
    _zip(folder / "BTCUSDT-1d-2024-12.zip", [(date(2024, 12, 30), 100.0), (date(2024, 12, 31), 101.0),
                                             (date(2025, 1, 1), 102.0)])
    late = folder / "BTCUSDT-1d-2025-01.zip"
    _zip(late, [(date(2025, 1, 2), 103.0)])
    late.write_bytes(b"not a zip: opening it would fail")      # a file after the cut is never opened
    closes = ct.read_closes(folder, date(2024, 12, 31))
    assert closes == {date(2024, 12, 30): 100.0, date(2024, 12, 31): 101.0}


def test_the_basis_takes_the_contract_nearest_ninety_days_inside_the_band_and_annualises_it():
    day = date(2023, 3, 5)
    spot = {day: 100.0}
    near = ct.Dated("BTCUSDT_230331", date(2023, 3, 31), {day: 101.0})        # 26 days: outside the band
    mid = ct.Dated("BTCUSDT_230630", date(2023, 6, 30), {day: 102.0})         # 117 days
    assert ct.basis(spot, [near, mid], day) == pytest.approx(0.02 * 365 / 117)
    nearer = ct.Dated("BTCUSDT_230526", date(2023, 5, 26), {day: 101.5})      # 82 days: nearer 90
    assert ct.basis(spot, [near, mid, nearer], day) == pytest.approx(0.015 * 365 / 82)
    assert ct.basis(spot, [near], day) is None, "no contract in the band"
    assert ct.basis({}, [mid], day) is None, "no spot bar"
    tie_a = ct.Dated("A", day + timedelta(days=80), {day: 101.0})
    tie_b = ct.Dated("B", day + timedelta(days=100), {day: 103.0})
    assert ct.basis(spot, [tie_b, tie_a], day) == pytest.approx(0.01 * 365 / 80), "a tie goes to the earlier delivery"


def test_the_state_needs_twenty_six_earlier_values_and_cuts_above_their_median():
    days = _sundays(80)
    value = {d: float(i % 10) for i, d in enumerate(days)}
    value[days[40]] = None
    s = ct.states(value, days)
    assert all(s[d] is None for d in days[:26])
    assert s[days[26]] is not None and s[days[40]] is None
    for i, d in enumerate(days[27:], start=27):
        if value[d] is None:
            continue
        earlier = [value[e] for e in days[max(0, i - 52):i] if value[e] is not None]
        med = sorted(earlier)[len(earlier) // 2] if len(earlier) % 2 else \
            (sorted(earlier)[len(earlier) // 2 - 1] + sorted(earlier)[len(earlier) // 2]) / 2
        assert s[d] == (-1 if value[d] > med else 1)
    gap = {d: (None if i % 3 else 1.0) for i, d in enumerate(days)}
    assert all(v is None for v in ct.states(gap, days).values()), "fewer than 26 valued in the last 52"


def test_the_shares_are_inverse_volatility_over_both_coins_or_nothing(monkeypatch):
    vols = {"BTCUSDT": 0.02, "ETHUSDT": 0.04}
    monkeypatch.setattr(ct.mbs, "trailing_vol", lambda m, s, d: vols[s])
    assert ct.shares(xsb.Market(), date(2022, 1, 2)) == pytest.approx({"BTCUSDT": 2 / 3, "ETHUSDT": 1 / 3})
    vols["ETHUSDT"] = None
    assert ct.shares(xsb.Market(), date(2022, 1, 2)) == {}


def test_the_overlap_closes_a_mirror_of_any_reference():
    days = _sundays(60)
    rng = random.Random(7)
    state = {d: (None if i < 10 else rng.choice((1, -1))) for i, d in enumerate(days)}
    other = {d: rng.gauss(0, 1) for d in days}
    out = ct.overlap(state, {"T01": other, "L29.heat": {d: -2.0 * s for d, s in state.items() if s is not None}})
    assert out["against"]["L29.heat"]["correlation"] == pytest.approx(-1.0)
    assert out["against"]["L29.heat"]["weeks"] == 50 and out["unread_weeks"] == 10
    assert out["passes"] is False
    assert ct.overlap(state, {"T01": other})["passes"] is (abs(ct.overlap(state, {"T01": other})["against"]["T01"]["correlation"]) < 0.5)


def test_the_references_are_l29s_records_and_its_four_axes(monkeypatch):
    days = _sundays(20)
    monkeypatch.setattr(tbs, "shares", lambda m, mem, day, lb: ({"A": 0.5, "B": 0.5}, {"A": -0.1, "B": 0.1}))
    l28 = {d: {"k": 1.5, "target": 0.01, "sigma": 0.01} for d in days}
    l29 = {a: {d: 1 for d in days} for a in tl.AXES}
    refs = ct.references(xsb.Market(), {}, days, l28, l29)
    assert set(refs) == {"T01", "T02", "L28", "L29.breadth", "L29.dominance", "L29.correlation", "L29.heat"}
    assert refs["T01"][days[0]] == pytest.approx(-1.0) and refs["L28"][days[0]] == pytest.approx(1.0)


def test_the_counts_read_no_return_and_stop_on_a_lopsided_year_or_thin_states(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("counts must not simulate a book")
    monkeypatch.setattr(xsb, "simulate", refuse)
    days = _sundays(104)
    share = {d: {"BTCUSDT": 0.6, "ETHUSDT": 0.4} for d in days}
    even = {d: (1 if (i // 4) % 2 else -1) for i, d in enumerate(days)}
    out = ct.counts(even, share, days)
    assert out["stop"]["stops"] is False and out["states"]["good"]["spells"] == 13
    lopsided = {d: (1 if i % 52 < 34 else -1) for i, d in enumerate(days)}
    assert ct.counts(lopsided, share, days)["stop"]["stops"] is True
    thin = {d: (1 if i < 100 else -1) for i, d in enumerate(days)}
    assert ct.counts(thin, share, days)["stop"]["thin"] is True


def test_the_availability_reports_counts_only():
    days = _sundays(60)
    value = {d: (None if i < 5 else float(i)) for i, d in enumerate(days)}
    out = ct.availability(value, ct.states(value, days))
    assert set(next(iter(out["years"].values()))) == {"decisions", "valued", "labelled"}
    assert out["first_label"] == days[31]


def test_the_commands_refuse_outside_the_sandbox_and_counts_need_a_passing_overlap(monkeypatch, tmp_path):
    assert ct.main(["carry-overlap"]) == ct.EXIT_USAGE
    monkeypatch.setattr(ct.xsb, "_in_sandbox", lambda: True)
    monkeypatch.setenv("RESEARCH_CACHE", str(tmp_path))
    assert ct.main(["carry-counts"]) == ct.EXIT_USAGE
    closed = tmp_path / "o.json"
    closed.write_text(json.dumps({"overlap": {"passes": False}}))
    assert ct.main(["carry-counts", "--overlap", str(closed)]) == ct.EXIT_USAGE, "closed at overlap"
    assert ct.main(["carry-overlap"]) == ct.EXIT_BLOCKED, "no contract types in an empty cache"
    with pytest.raises(SystemExit):
        ct.main(["carry-null"])                       # no later stage exists before Thomas answers
