"""The multi-asset trend leg (STRATEGY_BUNDLE_V0.1 §5, §9): how a price row becomes a return, when a weight earns,
what a position pays, and the rule. Synthetic markets only: no test reads the registered files."""

from __future__ import annotations

import json
import random
from datetime import date, timedelta

import pytest

from scripts.research import multi_asset_trend as mat

NAMES = list(mat.MARKETS)[:8]                            # BRENTOIL .. PLATINUM: none is a currency
D0 = date(2008, 1, 1)


def _weekdays(start: date, count: int) -> list[date]:
    out, day = [], start
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def _series(moves, start: date = D0) -> mat.Series:
    """A market whose traded price stays at 100 while the adjusted one carries the moves (so return = move)."""
    level, adjusted = 0.0, []
    for move in moves:
        level += 100.0 * move
        adjusted.append(level)
    return mat.Series(_weekdays(start, len(adjusted)), adjusted, [100.0] * len(adjusted))


def _noise(seed: int, count: int, drift: float = 0.0, sd: float = 0.01) -> list[float]:
    rng = random.Random(seed)
    return [drift + rng.gauss(0, sd) for _ in range(count)]


def _markets(count: int = 900, drift: float = 0.0, names=NAMES) -> dict[str, mat.Series]:
    return {s: _series(_noise(k, count, drift)) for k, s in enumerate(names)}


def test_what_was_registered_is_pinned():
    assert (mat.START, mat.END, mat.RECENT_FROM) == (date(1983, 10, 1), date(2024, 3, 31), date(2010, 1, 1))
    assert (mat.LOOKBACK, mat.VOL_DAYS, mat.CAP, mat.MIN_MARKETS, mat.COST) == (252, 30, 0.40, 8, 0.0012)
    assert mat.FUNDING_ANNUAL == pytest.approx(0.05475) and mat.NO_FUNDING == {"EUR", "GBP", "JPY"}
    assert len(mat.MARKETS) == 16 and "NIFTY" not in mat.MARKETS and mat.ALPHA_ONE_SIDED == 0.05


def test_a_return_divides_by_the_traded_price_and_survives_a_negative_adjusted_level():
    s = mat.Series(_weekdays(D0, 3), [-5.0, 0.0, 10.0], [50.0, 200.0, 210.0])
    assert s.returns == pytest.approx([0.0, 0.10, 0.05])
    with pytest.raises(mat.DataFault):
        mat.Series(_weekdays(D0, 2), [1.0, 2.0], [50.0, 0.0])


def _write(root, name, rows):
    for kind, column in (("adjusted", "price"), ("multiple", "PRICE")):
        (root / kind).mkdir(parents=True, exist_ok=True)
        body = "\n".join(f"{t},{a if kind == 'adjusted' else p}" for t, a, p in rows)
        (root / kind / f"{name}.csv").write_text(f"DATETIME,{column}\n{body}\n", encoding="utf-8")


def test_a_day_closes_at_its_last_row_with_both_prices_and_weekends_are_not_read(tmp_path):
    _write(tmp_path, "GOLD", [("2020-01-03 10:00:00", 1, 100), ("2020-01-03 20:00:00", 2, 100),
                              ("2020-01-03 23:00:00", "", 100), ("2020-01-05 23:00:00", 50, 100),
                              ("2020-01-06 23:00:00", 7, 100)])
    s = mat.read_series(tmp_path, "GOLD")
    assert s.days == [date(2020, 1, 3), date(2020, 1, 6)] and s.adjusted == [2.0, 7.0]
    assert s.returns[1] == pytest.approx(0.05)


def test_a_market_enters_after_a_full_lookback_and_leaves_when_its_price_is_stale():
    s = _series(_noise(1, 300))
    assert not mat.eligible(s, s.days[mat.LOOKBACK - 1]) and mat.eligible(s, s.days[mat.LOOKBACK])
    assert mat.eligible(s, s.days[-1] + timedelta(days=7)) and not mat.eligible(s, s.days[-1] + timedelta(days=8))


def test_the_window_starts_where_the_basket_stays_wide_enough():
    sizes = {date(2000, 1, 31): 8, date(2000, 2, 29): 7, date(2000, 3, 31): 8, date(2000, 4, 28): 9}
    assert mat.first_month(sizes) == date(2000, 4, 1)
    assert mat.first_month({date(2000, 1, 31): 7}) is None


def test_the_cap_holds_and_the_shares_still_sum_to_one():
    out = mat.capped({"a": 100.0, "b": 100.0, "c": 1.0, "d": 1.0})
    assert out == pytest.approx({"a": 0.4, "b": 0.4, "c": 0.1, "d": 0.1})
    assert mat.capped({"a": 1.0, "b": 1.0, "c": 2.0}, cap=0.6) == pytest.approx({"a": 0.25, "b": 0.25, "c": 0.5})


def test_weights_follow_the_sign_of_the_trailing_year_and_the_inverse_of_the_volatility():
    markets = _markets(400)
    calm, down = NAMES[0], NAMES[1]
    markets[calm] = _series(_noise(50, 400, 0.002, 0.005))
    markets[down] = _series(_noise(51, 400, -0.004, 0.01))
    day = markets[calm].days[-1]
    w = mat.weights(markets, day)
    assert sum(abs(v) for v in w.values()) == pytest.approx(1.0)
    assert w[calm] > 0 > w[down]
    i = markets[calm].position(day)
    ratio = mat.series_vol(markets[down], i) / mat.series_vol(markets[calm], i)
    assert abs(w[calm] / w[down]) == pytest.approx(ratio)
    with pytest.raises(mat.DataFault):
        mat.weights({s: markets[s] for s in NAMES[:7]}, day)


def test_the_trend_is_read_over_the_lookback_and_nothing_later_changes_it():
    markets = _markets(500)
    s = markets[NAMES[0]]
    day = s.days[400]
    before = mat.weights(markets, day)
    changed = dict(markets)
    changed[NAMES[0]] = mat.Series(s.days, s.adjusted[:401] + [v + 900 for v in s.adjusted[401:]], s.raw)
    assert mat.weights(changed, day) == before
    lifted = dict(markets)                               # the price exactly LOOKBACK days ago decides the sign
    for step, sign in ((1, -1), (-1, 1)):
        adjusted = list(s.adjusted)
        adjusted[400 - mat.LOOKBACK] = adjusted[400] + step
        adjusted[400 - mat.LOOKBACK + 1] = adjusted[400 - mat.LOOKBACK - 1] = adjusted[400] - step
        lifted[NAMES[0]] = mat.Series(s.days, adjusted, s.raw)
        assert mat.weights(lifted, day)[NAMES[0]] * sign > 0


def test_a_weight_trades_the_day_after_it_is_set_and_earns_from_the_day_after_that():
    markets = _markets(420)
    days = mat.calendar(markets)
    decision = [d for d in mat.month_ends(days) if d >= days[mat.LOOKBACK]][0]
    traded, earning = days[days.index(decision) + 1], days[days.index(decision) + 2]
    daily = mat.simulate(markets, decision, days[-1])
    w = mat.weights(markets, decision)
    assert daily[decision]["cost"] == 0 and daily[traded]["gross"] == 0
    assert daily[traded]["cost"] == pytest.approx(mat.COST)      # from flat to a total position of one
    assert daily[earning]["gross"] == pytest.approx(sum(v * markets[s].by_day[earning] for s, v in w.items()))
    later = [d for d in mat.month_ends(days) if d > decision][0]
    trade = days[days.index(later) + 1]
    new = mat.weights(markets, later)
    drift = lambda day: sum(abs(w[s] * markets[s].by_day[day]) for s in w)  # noqa: E731
    assert daily[earning]["cost"] == pytest.approx(mat.COST * drift(earning)) and drift(earning) > 0
    assert daily[trade]["cost"] == pytest.approx(mat.COST * (drift(trade) + sum(abs(new[s] - w[s]) for s in w)))


def test_longs_pay_funding_for_every_night_and_shorts_and_currencies_pay_none():
    names = NAMES[:7] + ["EUR"]
    markets = _markets(420, names=names)
    days = mat.calendar(markets)
    start = [d for d in mat.month_ends(days) if d >= days[mat.LOOKBACK]][0]
    signs = dict.fromkeys(names, 1)
    signs[names[0]] = -1
    daily = mat.simulate(markets, start, days[-1], signs)
    w = mat.weights(markets, start, signs)
    monday = next(d for d in days if d > start + timedelta(days=4) and d.weekday() == 0)
    paying = sum(v for s, v in w.items() if v > 0 and s != "EUR")
    assert daily[monday]["funding"] == pytest.approx(paying * mat.FUNDING_ANNUAL * 3 / 365)
    row = daily[monday]
    assert row["net"] == pytest.approx(row["gross"] - row["cost"] - row["funding"])


def test_the_rule_needs_both_lines():
    old, new = [f"{y}-{m:02d}" for y in range(1990, 2010) for m in range(1, 13)], \
               [f"{y}-{m:02d}" for y in range(2010, 2024) for m in range(1, 13)]
    wave = lambda months, mean: {m: mean + (0.01 if k % 2 else -0.01) for k, m in enumerate(months)}  # noqa: E731
    assert mat.verdict({**wave(old, 0.005), **wave(new, 0.005)})["verdict"] == "LEG_PASS"
    faded = mat.verdict({**wave(old, 0.01), **wave(new, -0.001)})
    assert faded["mean_above_zero"] and not faded["above_zero_since_2010"] and faded["verdict"] == "LEG_FAIL"
    weak = mat.verdict({**wave(old, 0.0003), **wave(new, 0.0003)})
    assert weak["above_zero_since_2010"] and not weak["mean_above_zero"] and weak["verdict"] == "LEG_FAIL"
    edge = mat.verdict({**wave(old, 0.0009), **wave(new, 0.0009)})      # one-sided 0.05 passes where two-sided would not
    assert 0.025 < edge["p_one_sided"] <= 0.05 and edge["verdict"] == "LEG_PASS"
    assert not mat.verdict({**wave(old, -0.005), **wave(new, -0.005)})["mean_above_zero"]


def test_a_trending_market_passes_and_a_driftless_one_does_not():
    start, end = date(2009, 3, 1), date(2013, 12, 31)
    count = 1600
    trending = {s: _series(_noise(k, count, 0.0015 if k % 2 else -0.0015)) for k, s in enumerate(NAMES)}
    report = mat.measure(trending, start, end)
    assert report["verdict"] == "LEG_PASS" and report["annual_sharpe"] > 1
    assert report["shown_only"]["always_long"]["annual_sharpe"] < report["annual_sharpe"]
    assert len(report["shown_only"]["random_sign_annual_sharpes"]) == mat.RANDOM_BOOKS
    assert mat.measure(_markets(count), start, end)["verdict"] == "LEG_FAIL"


def test_an_impossible_move_is_named_by_date_only():
    moves = _noise(3, 50)
    moves[20] = -0.6
    s = _series(moves)
    assert mat.faults({"GOLD": s, "EUR": _series(_noise(4, 50))}) == {"GOLD": [s.days[20].isoformat()]}


def test_run_refuses_outside_the_sandbox_and_on_other_files(tmp_path, monkeypatch, capsys):
    assert mat.main(["run", "--cache", str(tmp_path)]) == mat.EXIT_USAGE
    monkeypatch.setattr(mat.xsb, "_in_sandbox", lambda: True)
    assert mat.main(["run", "--cache", str(tmp_path)]) == mat.EXIT_BLOCKED        # no files at all
    root = mat.source_dir(tmp_path)
    for name in mat.MARKETS.values():
        _write(root, name, [("2020-01-03 23:00:00", 1, 100), ("2020-01-06 23:00:00", 2, 100)])
    capsys.readouterr()
    assert mat.main(["run", "--cache", str(tmp_path)]) == mat.EXIT_BLOCKED
    out = capsys.readouterr()
    assert "not the registered ones" in out.err and out.out == ""
    monkeypatch.setattr(mat, "FILES_SHA256", mat.files_digest(root))
    assert mat.main(["run", "--cache", str(tmp_path)]) == mat.EXIT_BLOCKED
    assert "registered window" in capsys.readouterr().err


def test_run_reads_registered_files_to_a_report(tmp_path, monkeypatch, capsys):
    root = mat.source_dir(tmp_path)
    for k, name in enumerate(mat.MARKETS.values()):
        s = _series(_noise(k, 1100))
        _write(root, name, [(f"{d} 23:00:00", a, p) for d, a, p in zip(s.days, s.adjusted, s.raw)])
    first = mat.first_month(mat.basket_sizes(mat.load(root)))
    monkeypatch.setattr(mat.xsb, "_in_sandbox", lambda: True)
    monkeypatch.setattr(mat, "FILES_SHA256", mat.files_digest(root))
    monkeypatch.setattr(mat, "START", first)
    monkeypatch.setattr(mat, "END", date(2012, 2, 29))
    monkeypatch.setattr(mat, "measure", lambda markets, _m=mat.measure: _m(markets, mat.START, mat.END))
    assert mat.main(["run", "--cache", str(tmp_path)]) == mat.EXIT_OK
    report = json.loads(capsys.readouterr().out)
    assert {"verdict", "p_one_sided", "above_zero_since_2010", "annual_sharpe", "volatility_pct_per_year",
            "max_drawdown_pct", "decades_net_pct_per_year", "shown_only", "files_sha256", "source"} <= set(report)
    assert report["verdict"] in ("LEG_PASS", "LEG_FAIL") and report["span"][0] == first.isoformat()


def test_plan_shows_counts_and_no_result(tmp_path, capsys):
    root = mat.source_dir(tmp_path)
    for name in mat.MARKETS.values():
        _write(root, name, [("2020-01-03 23:00:00", 1, 100), ("2020-01-06 23:00:00", 2, 100)])
    assert mat.main(["plan", "--cache", str(tmp_path)]) == mat.EXIT_OK
    assert set(json.loads(capsys.readouterr().out)) == {"files_sha256", "first_month", "faults", "series",
                                                        "markets_per_year_min"}
