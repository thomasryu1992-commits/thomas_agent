"""H6c (Thomas 2026-12-23, ``docs/proposals/H6C_UNIT_AUTHORITY_V0.1.md`` HQ1–HQ7 all A).

Pinned here: before the switch the fire is what it was (block, alert, files); the switch is written once, only at
a terminal and only while the shadow is askable at that moment; after it a deposit or a withdrawal does not move
the verdict, a held or broken path gives none and never the raw one, a reset takes one of four reasons and starts
the peak at the next point, the raw peak and its log lines are left alone, and each notice goes out as decided,
with no amount and no NAV/unit in it. No real account, amount or file is read.
"""

from __future__ import annotations

import ast
import json
import pathlib

import pytest

from runtime.mvp_runtime.errors import ToolError
from runtime.mvp_runtime.holdings import baseline_log, board, cash_flows, combined, store, unit_authority, unit_shadow
from tests._h6d_support import CURRENT_OK, events, iso, ledger, ms, resolve, set_cutover, toss_fire
from tests.test_mvp_runtime_holdings import (  # noqa: F401 — gate_open and creds are fixtures
    NOW, _complete, _fire, _toss, creds, gate_open, operator_mod,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]
DAY, HOUR = 86_400_000, 3_600_000
START = ms(NOW) - 20 * DAY          # so that a store fire at NOW lands after every point written here


class Book:
    """A real ledger and point log: ``point`` is a complete fire, ``flow`` one the quiet-window rule closes."""

    def __init__(self, state_dir):
        self.dir, self.cash = state_dir, 1_000_000.0
        set_cutover(state_dir, iso(START - DAY))
        toss_fire(state_dir, self.cash, iso(START))

    def at(self, day: float) -> str:
        return iso(START + int(day * DAY))

    def point(self, day: float, nav: float, *, ready: bool = True) -> str:
        unit_shadow.record_point(self.dir, at=self.at(day), nav_krw=nav, usd_krw_rate=1400.0, asset_price_usdt={},
                                 h6_ready=ready)
        return self.at(day)

    def flow(self, day: float, amount: float, orders=()) -> None:
        toss_fire(self.dir, self.cash, iso(ms(self.at(day)) - HOUR))
        self.cash += amount
        toss_fire(self.dir, self.cash, self.at(day), orders)

    def judge(self, day: float) -> unit_authority.Judgement | None:
        return unit_authority.judge(self.dir, now=self.at(day), shadow=unit_shadow.shadow(self.dir))

    def switch(self, day: float = 15.01, **kw):
        return unit_authority.set_authority(self.dir, **{"requested_by": "thomas", "confirm": "unitized-v1",
                                                         "interactive": True, "now": self.at(day), **kw})


@pytest.fixture
def book(tmp_path):
    """Fifteen days, one deposit and one withdrawal: NAV/unit 100 → 110 (the peak) → 104.5."""
    b = Book(store.state_dir(tmp_path))
    b.point(0, 10_000_000)
    b.flow(1, 1_000_000)
    b.point(1, 12_000_000)             # 11.0M without the deposit: 110
    b.flow(2, -1_000_000)
    b.point(2, 11_000_000)             # 110 still
    b.point(15, 10_450_000)            # 104.5
    return b


@pytest.fixture
def switched(book):
    book.switch()
    return book


def _text(judged) -> str:
    return " ".join(text for _, text in judged.notices)


def _deliver(book, judged, day) -> list[str]:
    for token, _ in judged.notices:
        unit_authority.mark_told(book.dir, token, now=book.at(day))
    return [token for token, _ in judged.notices]


# --- the switch (HQ1–HQ3) -------------------------------------------------------------------------------------

def test_the_switch_takes_the_shadows_path_over_as_it_stands(book):
    shadow = unit_shadow.shadow(book.dir)
    assert shadow["h6c_askable"] is True and shadow["nav_per_unit"] == 104.5
    row = book.switch()
    assert (row["started_at"], row["as_of"], row["nav_per_unit"], row["peak_nav_per_unit"], row["peak_at"]) == (
        book.at(0), book.at(15), "104.5000", "110.0000", shadow["peak_at"])
    assert row["units"] == "100000.00000000" and row["accounting_mode"] == cash_flows.UNIT_MODE
    judged = book.judge(15)
    assert (judged.state, judged.drawdown_pct) == (combined.STATE_CLEAR, -5.0)
    assert judged.notices == []
    (line,) = baseline_log.unit_rows(book.dir)
    assert line["cause"] == "unitization" and line["scope_version"] == "unitized-v1"
    assert (line["previous_scope_version"], line["new_baseline_nav_per_unit"]) == ("v1", "110.0000")


def test_the_switch_is_written_once(switched):
    before = cash_flows.ledger_path(switched.dir).read_bytes()
    with pytest.raises(ToolError) as exc:
        switched.switch(15.02)
    assert exc.value.reason_code == unit_authority.UNIT_AUTHORITY_REFUSED and "already set" in str(exc.value)
    with pytest.raises(ToolError):
        unit_authority.preview(switched.dir)                   # refused before anything is asked
    assert cash_flows.ledger_path(switched.dir).read_bytes() == before


@pytest.mark.parametrize("kw", [{"interactive": False}, {"requested_by": " "}, {"confirm": "y"}, {"confirm": ""}])
def test_the_switch_needs_a_terminal_a_name_and_the_typed_scope(book, kw):
    with pytest.raises(ToolError) as exc:
        book.switch(**kw)
    assert exc.value.reason_code == unit_authority.UNIT_AUTHORITY_REFUSED
    assert unit_authority.standing(book.dir) == unit_authority.OFF


def test_the_switch_is_refused_while_the_shadow_is_not_askable_at_that_moment(book):
    book.flow(15.5, 12_345)                 # not a round amount: an open exception
    book.point(15.5, 10_462_345)
    for attempt in (lambda: unit_authority.preview(book.dir), book.switch):
        with pytest.raises(ToolError) as exc:
            attempt()
        assert exc.value.reason_code == unit_authority.UNIT_AUTHORITY_REFUSED and "held" in str(exc.value)
    assert unit_authority.standing(book.dir) == unit_authority.OFF
    assert baseline_log.unit_rows(book.dir) == []


def test_a_switch_that_stopped_before_its_baseline_line_is_finished_by_the_next_fire(book, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(unit_authority, "_ensure_baseline", lambda *a, **k: None)
        book.switch()
    assert baseline_log.unit_rows(book.dir) == [] and unit_authority.standing(book.dir) == unit_authority.ON
    book.judge(15)
    book.judge(15)
    assert [r["cause"] for r in baseline_log.unit_rows(book.dir)] == ["unitization"]


# --- before the switch ----------------------------------------------------------------------------------------

def test_before_the_switch_there_is_no_judgement_and_nothing_is_written(book):
    files = {p.name: p.read_bytes() for p in book.dir.iterdir()}
    assert book.judge(15) is None
    assert {p.name: p.read_bytes() for p in book.dir.iterdir()} == files


def test_an_unreadable_ledger_before_the_switch_is_still_before_the_switch(book):
    path = cash_flows.ledger_path(book.dir)
    path.write_text(path.read_text(encoding="utf-8").replace("cutover_set", "cutover_sat"), encoding="utf-8")
    assert unit_authority.judge(book.dir, now=book.at(15), shadow={"state": "broken"}) is None


# --- the verdict ----------------------------------------------------------------------------------------------

def test_a_deposit_and_a_withdrawal_do_not_move_the_verdict(switched):
    switched.flow(16, -5_000_000)
    switched.point(16, 5_450_000)                              # the market did nothing
    judged = switched.judge(16)
    assert (judged.state, judged.drawdown_pct) == (combined.STATE_CLEAR, -5.0)      # raw: about -55 %
    switched.flow(17, 5_000_000)
    switched.point(17, 9_360_000)                              # 4.36M of the old money: a real fall of 20 %
    judged = switched.judge(17)
    assert (judged.state, judged.drawdown_pct) == (combined.STATE_BREACHED, -24.0)  # raw would read about -22


@pytest.mark.parametrize(("nav", "state"), [(8_800_000, "breached"), (8_801_100, "clear")])
def test_the_limit_is_minus_twenty_from_the_unit_peak(switched, nav, state):
    switched.point(16, nav)
    assert switched.judge(16).state == state


def test_a_fire_that_added_no_point_has_no_verdict(switched):
    judged = switched.judge(16)                                # the NAV was incomplete: no point at this fire
    assert (judged.state, judged.drawdown_pct, judged.notices) == (combined.STATE_UNKNOWN, None, [])


def test_a_held_path_has_no_verdict_and_reminds_once_a_day_until_it_clears(switched):
    switched.flow(16, 12_345)
    switched.point(16, 10_462_345)
    judged = switched.judge(16)
    assert (judged.state, judged.drawdown_pct) == (combined.STATE_HELD, None)
    day = switched.at(16)[:10]
    assert _deliver(switched, judged, 16) == [f"withheld_day={day}"]
    assert "보류" in _text(judged) and "1건" in _text(judged)
    assert switched.judge(16).notices == []                    # told today
    later = switched.at(17)
    judged = unit_authority.judge(switched.dir, now=later, shadow=unit_shadow.shadow(switched.dir))
    assert [token for token, _ in judged.notices] == [f"withheld_day={later[:10]}"]
    target = next(r["source_event_key"] for r in reversed(events(switched.dir, cash_flows.EVENT_TOSS_RESIDUAL)))
    resolve(switched.dir, target, "income", now=later)
    switched.point(17, 10_450_000)
    judged = switched.judge(17)
    assert (judged.state, judged.notices) == (combined.STATE_CLEAR, [])


def test_the_withheld_day_turns_at_nine_in_korea(switched):
    held = {"state": "held", "held": 1, "held_reason": "open_exception"}
    def tokens(now, told):
        return [t for t, _ in unit_authority._notices(told, held, "held", None, [], 0, now=now)]
    told = {"withheld_day": "2026-12-23"}
    assert tokens("2026-12-23T23:33:00Z", told) == []                               # 08:33 KST on the 24th
    assert tokens("2026-12-24T00:33:00Z", told) == ["withheld_day=2026-12-24"]      # 09:33 KST


# --- failure never falls back to the raw verdict ---------------------------------------------------------------

def _tamper_points(book):
    path = unit_shadow.path(book.dir)
    path.write_text(path.read_text(encoding="utf-8").replace("10450000", "10450001"), encoding="utf-8")


def _tamper_ledger(book):
    path = cash_flows.ledger_path(book.dir)
    path.write_text(path.read_text(encoding="utf-8").replace("cutover_set", "cutover_sat"), encoding="utf-8")


def _older_ledger(book):
    path = cash_flows.ledger_path(book.dir)
    path.write_text("\n".join(path.read_text(encoding="utf-8").splitlines()[:-1]) + "\n", encoding="utf-8")


def _shortened_after_the_switch(book):
    book.flow(16, 1_000_000)                                   # lines after the switch, then an older copy
    path = cash_flows.ledger_path(book.dir)
    path.write_text("\n".join(path.read_text(encoding="utf-8").splitlines()[:-1]) + "\n", encoding="utf-8")


def _lost_points(book):
    unit_shadow.path(book.dir).unlink()
    book.point(17, 9_000_000)                                  # this fire's own point: a valid chain of one


def _older_points(book):
    path = unit_shadow.path(book.dir)
    path.write_text("\n".join(path.read_text(encoding="utf-8").splitlines()[:-1]) + "\n", encoding="utf-8")
    book.point(17, 9_000_000)


def _rebuilt_points(book):
    unit_shadow.path(book.dir).unlink()
    for day in (14, 15, 17):                                   # the switch's last point is there, its start is not
        book.point(day, 9_000_000)


@pytest.mark.parametrize(("damage", "code"), [
    (_rebuilt_points, unit_authority.UNIT_PATH_LOST),
    (_lost_points, unit_authority.UNIT_PATH_LOST),
    (_older_points, unit_authority.UNIT_PATH_LOST),
    (_tamper_points, unit_shadow.NAV_POINTS_TAMPERED),
    (_tamper_ledger, unit_authority.UNIT_AUTHORITY_LINE_MISSING),
    (_older_ledger, unit_authority.UNIT_AUTHORITY_LINE_MISSING),
    (_shortened_after_the_switch, cash_flows.LEDGER_TAMPERED),
])
def test_a_broken_record_withholds_the_verdict_and_says_so_daily(switched, damage, code):
    damage(switched)
    judged = unit_authority.judge(switched.dir, now=switched.at(17), shadow={"state": "running"})
    if damage is _tamper_ledger:
        code = cash_flows.LEDGER_TAMPERED                      # the chain itself does not verify
    assert (judged.state, judged.drawdown_pct) == (combined.STATE_UNKNOWN, None)
    assert judged.shadow == {"state": "broken", "error": code, "authority": True, "h6c_askable": False}
    assert [t for t, _ in judged.notices] == [f"withheld_day={switched.at(17)[:10]}"] and code in _text(judged)


def test_an_unreadable_file_before_the_switch_is_still_before_it(book, monkeypatch):
    def denied(_state_dir):
        raise OSError("denied")

    monkeypatch.setattr(cash_flows, "verify", denied)
    assert unit_authority.standing(book.dir) == unit_authority.OFF


def test_the_readiness_and_the_summary_do_not_see_the_unit_lines(book):
    def judged():
        ready = cash_flows.readiness(book.dir, now=book.at(16), current=CURRENT_OK)
        counts = cash_flows.summary(book.dir)
        return ready["checks"], ready["ready"], ready["exceptions"], {**counts, "events": None}

    book.flow(16, 1_000_000)
    book.point(16, 11_450_000)
    before, lines = judged(), len(ledger(book.dir))
    book.switch(16)
    unlanded = judged()
    book.flow(16.5, 1_000_000)
    book.point(16.5, 12_450_000)
    without = judged()
    book.judge(16.5)
    assert before == unlanded and judged() == without
    assert [r["event"] for r in ledger(book.dir)[lines:] if r["event"] in cash_flows.UNIT_EVENTS] == [
        cash_flows.EVENT_UNIT_AUTHORITY, cash_flows.EVENT_UNITS_CHANGED]


def test_a_fire_whose_own_point_failed_is_not_computed_around(switched):
    judged = unit_authority.judge(switched.dir, now=switched.at(15), shadow={"state": "broken", "error": "X"})
    assert judged.state == combined.STATE_UNKNOWN and judged.shadow["error"] == "X"


# --- units_changed --------------------------------------------------------------------------------------------

def test_each_flow_after_the_switch_leaves_one_line_and_none_before_it(switched):
    assert events(switched.dir, cash_flows.EVENT_UNITS_CHANGED) == []
    switched.flow(16, 1_045_000 - 5_000)                       # 1,040,000: a round deposit
    switched.point(16, 10_450_000 + 1_040_000)
    switched.judge(16)
    state = cash_flows.state_path(switched.dir).stat().st_mtime_ns
    switched.judge(16)
    assert cash_flows.state_path(switched.dir).stat().st_mtime_ns == state     # nothing new: nothing written
    (line,) = events(switched.dir, cash_flows.EVENT_UNITS_CHANGED)
    assert (line["kind"], line["landed_at"]) == ("deposit", switched.at(16))
    assert float(line["units_delta"]) == pytest.approx(1_040_000 / 104.5)
    assert float(line["units_after"]) == pytest.approx(100_000 + 1_040_000 / 104.5)
    assert line["accounting_mode"] == cash_flows.UNIT_MODE


def test_a_flow_confirmed_late_lands_at_its_own_point_and_before_the_later_ones(switched):
    switched.flow(16, 12_345)                                  # nobody has said what it is
    switched.point(16, 10_462_345)
    switched.judge(16)
    switched.flow(17, 1_000_000)
    switched.point(17, 11_462_345)
    switched.judge(17)
    assert events(switched.dir, cash_flows.EVENT_UNITS_CHANGED) == []       # held: the later one is not applied
    target = next(r["source_event_key"] for r in events(switched.dir, cash_flows.EVENT_TOSS_RESIDUAL)
                  if r["residual"].startswith("12345"))
    resolve(switched.dir, target, "deposit", now=switched.at(17))
    judged = switched.judge(17)
    lines = events(switched.dir, cash_flows.EVENT_UNITS_CHANGED)
    assert [line["landed_at"] for line in lines] == [switched.at(16), switched.at(17)]
    assert float(lines[1]["units_after"]) == pytest.approx(
        100_000 + float(lines[0]["units_delta"]) + float(lines[1]["units_delta"]))
    assert judged.drawdown_pct == -5.0


def test_a_flow_closed_again_as_income_keeps_its_line_and_leaves_the_units(switched):
    switched.flow(16, 1_000_000)
    switched.point(16, 11_450_000)
    assert switched.judge(16).drawdown_pct == -5.0
    target = events(switched.dir, cash_flows.EVENT_TOSS_RESIDUAL)[-1]["source_event_key"]
    resolve(switched.dir, target, "income", now=switched.at(16))
    judged = switched.judge(16)
    assert judged.drawdown_pct == 0.0 and judged.shadow["nav_per_unit"] == 114.5       # the replay decides
    assert len(events(switched.dir, cash_flows.EVENT_UNITS_CHANGED)) == 1              # as first applied


def test_only_unit_lines_go_through_the_unit_door(book):
    with pytest.raises(ToolError) as exc:
        cash_flows.commit_unit_lines(book.dir, now=book.at(15), build=lambda _rows: [
            {"event": cash_flows.EVENT_FLOW, "source_event_key": "x"}])
    assert exc.value.reason_code == cash_flows.EVENT_INVALID


# --- the reset (HQ6) ------------------------------------------------------------------------------------------

def test_a_reset_starts_the_peak_at_the_next_point_and_is_answered_once(switched):
    unit_authority.mark_told(switched.dir, "drawdown=breached", now=switched.at(15))
    unit_authority.reset_peak(switched.dir, reason="data_repair", requested_by="thomas", now=switched.at(15.5))
    assert switched.judge(15).drawdown_pct == -5.0             # no point since: the old peak still stands
    assert unit_authority.read_told(switched.dir)["drawdown"] == "clear"
    switched.point(16, 10_000_000)
    for _ in range(2):
        judged = switched.judge(16)
    assert (judged.state, judged.drawdown_pct, judged.notices) == ("clear", 0.0, [])
    assert judged.shadow["peak_nav_per_unit"] == 100.0
    rows = baseline_log.unit_rows(switched.dir)
    assert [(r["event"], r.get("cause"), r.get("reason")) for r in rows] == [
        ("baseline_set", "unitization", None), ("reset_requested", None, "data_repair"),
        ("baseline_set", "after_reset", None)]
    assert rows[2]["answers"] == rows[1]["baseline_id"] and rows[2]["baseline_at"] == switched.at(16)
    switched.point(17, 9_000_000)
    assert switched.judge(17).drawdown_pct == -10.0


@pytest.mark.parametrize("reason", ["", "withdrew 5M KRW", "deposit", "data repair"])
def test_a_reset_takes_only_the_four_reasons(switched, reason):
    with pytest.raises(ToolError) as exc:
        unit_authority.reset_peak(switched.dir, reason=reason, requested_by="thomas")
    assert exc.value.reason_code == baseline_log.BASELINE_RESET_REFUSED
    assert len(baseline_log.unit_rows(switched.dir)) == 1


def test_the_two_baselines_read_only_their_own_lines(switched):
    raw = baseline_log.append(switched.dir, baseline_log.EVENT_RESET_REQUESTED, at=switched.at(15.1),
                              fields={"reason": "r", "scope_version": "v1"})
    unit_authority.reset_peak(switched.dir, reason="operator_correction", requested_by="t", now=switched.at(15.2))
    assert baseline_log.pending_reset(switched.dir)["baseline_id"] == raw["baseline_id"]
    assert baseline_log.last(switched.dir)["baseline_id"] == raw["baseline_id"]
    assert combined._baseline_id(switched.dir) is None         # the unit line is not the raw peak's baseline


# --- the notices ----------------------------------------------------------------------------------------------

def test_the_breach_and_the_return_are_each_told_once(switched):
    switched.point(16, 8_700_000)
    judged = switched.judge(16)
    assert _deliver(switched, judged, 16)[0] == "drawdown=breached" and "-20.9%" in _text(judged)
    assert [t for t, _ in switched.judge(16).notices if t.startswith("drawdown")] == []
    switched.point(17, 10_000_000)
    judged = switched.judge(17)
    assert "drawdown=clear" in _deliver(switched, judged, 17) and "한도 안으로" in _text(judged)
    assert switched.judge(17).notices == []


def test_an_undelivered_notice_is_offered_again(switched):
    switched.point(16, 8_700_000)
    assert switched.judge(16).notices == switched.judge(16).notices != []


def test_q1_is_told_at_the_first_fifteen_and_again_at_the_next_high_once_each(switched):
    switched.point(16, 9_350_000)                              # 93.5 from 110: exactly -15 %
    judged = switched.judge(16)
    assert _deliver(switched, judged, 16) == [f"q1_reached_at={switched.at(16)}"] and "Q1" in _text(judged)
    switched.point(17, 10_990_000)
    assert switched.judge(17).notices == []                    # 109.9 is not above 110
    switched.point(18, 11_010_000)
    assert _deliver(switched, switched.judge(18), 18) == [f"q1_recovered_at={switched.at(18)}"]
    switched.point(18.5, 9_000_000)
    switched.point(19, 12_000_000)
    assert switched.judge(19).notices == []                    # once in a lifetime


def test_q1_counts_a_touch_seen_only_when_a_hold_clears_but_nothing_before_the_switch(tmp_path):
    b = Book(store.state_dir(tmp_path))
    b.point(0, 10_000_000)
    b.point(0.5, 8_000_000)                                    # -20 % while it was only a shadow
    b.flow(1, 1_000_000)
    b.point(1, 11_000_000)
    b.flow(2, -1_000_000)
    b.point(2, 10_000_000)
    b.point(15, 10_000_000)
    b.switch()
    assert b.judge(15).notices == []
    b.flow(16, 12_345)
    b.point(16, 10_012_345)
    b.point(16.5, 8_000_000)
    b.point(17, 9_900_000)
    assert not [t for t, _ in b.judge(17).notices if t.startswith("q1")]
    resolve(b.dir, events(b.dir, cash_flows.EVENT_TOSS_RESIDUAL)[-1]["source_event_key"], "income", now=b.at(17))
    assert [t for t, _ in b.judge(17).notices] == [f"q1_reached_at={b.at(16.5)}"]


def test_a_reset_peak_does_not_lower_q1s_bar(switched):
    switched.point(16, 9_000_000)
    _deliver(switched, switched.judge(16), 16)
    unit_authority.reset_peak(switched.dir, reason="operator_correction", requested_by="t", now=switched.at(16.5))
    switched.point(17, 9_100_000)
    switched.point(18, 9_500_000)                              # a new high only since the reset
    judged = switched.judge(18)
    assert judged.drawdown_pct == 0.0 and judged.notices == []


def test_no_notice_carries_an_amount_or_the_unit_value(switched):
    switched.point(16, 8_700_000)
    switched.point(17, 11_500_000)
    texts = [text for day in (16, 17) for _, text in switched.judge(day).notices]
    unit_authority.mark_told(switched.dir, f"q1_reached_at={switched.at(16)}", now=switched.at(17))
    texts += [text for _, text in switched.judge(17).notices]
    texts += [t for _, t in unit_authority._notices({}, {"state": "held", "held": 1, "held_reason": "unvalued_flow"},
                                                    "held", None, [], 0, now=NOW)]
    assert len(texts) >= 3
    for text in texts:
        for leak in ("원)", "KRW", "NAV/unit", "8,700", "8700", "87.0", "115", "11,500"):
            assert leak not in text, (leak, text)


# --- the fire -------------------------------------------------------------------------------------------------

def _live(monkeypatch, total):
    """A store fire at NOW over the book's state: a synthetic complete total, and no Toss pass of its own."""
    _toss(monkeypatch)
    _complete(monkeypatch, total=total)
    monkeypatch.setattr(store.cash_flows, "collect_toss", lambda *a, **k: None)


def _raw(monkeypatch, state="breached", pct=-55.0):
    real = store.combined.combine

    def combine(*args, **kwargs):
        block = real(*args, **kwargs)
        block.update({"drawdown_state": state, "drawdown_pct": pct, "peak_total_krw": 99.0})
        return block

    monkeypatch.setattr(store.combined, "combine", combine)


def test_a_fire_before_the_switch_keeps_the_raw_verdict_alert_and_keys(monkeypatch, gate_open, tmp_path, book):  # noqa: F811
    _live(monkeypatch, 10_450_000)
    _raw(monkeypatch)
    result = store.refresh(now=NOW, root=tmp_path)
    block = json.loads(store.snapshot_path(tmp_path).read_text(encoding="utf-8"))["combined"]
    assert result["alert"][0] == "breached" and result["unit_notices"] == []
    assert block["drawdown_pct"] == -55.0 and not unit_authority.AUTHORITY_KEYS & set(block)
    assert not unit_authority.told_path(book.dir).exists() and baseline_log.unit_rows(book.dir) == []
    assert "deposits/withdrawals read as drawdown" in store.load_holdings_view(now=NOW, root=tmp_path)[0]


def test_a_fire_after_the_switch_judges_by_the_unit_and_shows_the_raw_beside_it(
        monkeypatch, gate_open, tmp_path, switched):  # noqa: F811
    _live(monkeypatch, 10_450_000)
    _raw(monkeypatch)
    result = store.refresh(now=NOW, root=tmp_path)
    assert result["alert"] is None and result["unit_notices"] == []
    assert result["status"].endswith("unit drawdown clear")
    local = json.loads(store.local_path(tmp_path).read_text(encoding="utf-8"))["combined"]
    assert unit_authority.AUTHORITY_KEYS <= set(local) <= combined.COMBINED_KEYS | unit_authority.AUTHORITY_KEYS
    assert (local["drawdown_state"], local["drawdown_pct"], local["drawdown_basis"]) == ("clear", -5.0, "unit")
    assert (local["raw_drawdown_state"], local["raw_drawdown_pct"]) == ("breached", -55.0)
    text, data = store.load_holdings_view(now=NOW, root=tmp_path)
    assert "drawdown    : -5.0% (limit -20%) by NAV/unit" in text
    assert "raw NAV drawdown: -55.0% from the peak above (display only" in text
    assert "the drawdown is judged by this (H6c)" in text and "BREACHED" not in text
    assert "units" not in json.dumps(data["unit_shadow"]).replace("nav_per_unit", "")      # never the units


def test_the_scheduler_sends_each_unit_notice_and_marks_it_after_delivery(
        monkeypatch, gate_open, tmp_path, switched):  # noqa: F811
    from runtime.mvp_runtime.errors import OperatorBlocked

    _live(monkeypatch, 8_700_000)
    sent, down = [], [True]

    def notify(channel, text, **_kw):
        if down[0]:
            raise OperatorBlocked("CHANNEL_DOWN", "down")
        if "입출금을 뺀" in text:                               # other holdings notices ride the same fire
            sent.append(text)

    monkeypatch.setattr(operator_mod, "select_operator_channel", lambda **_kw: "channel")
    monkeypatch.setattr(operator_mod, "notify_operator", notify)
    assert "unit drawdown not sent:CHANNEL_DOWN" in _fire(tmp_path)
    assert unit_authority.read_told(switched.dir) == {}
    down[0] = False
    status = _fire(tmp_path)
    assert "unit drawdown told" in status and "unit q1_reached_at told" in status and len(sent) == 2
    assert unit_authority.read_told(switched.dir)["drawdown"] == "breached"
    again = _fire(tmp_path)
    assert "unit drawdown told" not in again and "q1_reached_at" not in again and len(sent) == 2
    assert combined.read_told(switched.dir) == combined.STATE_CLEAR            # the raw mark is not this one's


def test_a_fire_that_cannot_tell_whether_it_was_switched_gives_no_verdict(
        monkeypatch, gate_open, tmp_path, switched):  # noqa: F811
    _live(monkeypatch, 10_450_000)
    _raw(monkeypatch)

    def unreadable(_state_dir):
        raise ToolError(baseline_log.BASELINE_LOG_TAMPERED, "x")

    monkeypatch.setattr(unit_authority, "standing", unreadable)
    result = store.refresh(now=NOW, root=tmp_path)
    block = json.loads(store.snapshot_path(tmp_path).read_text(encoding="utf-8"))["combined"]
    assert result["alert"] is None and block["drawdown_state"] == "unknown" and block["drawdown_pct"] is None


@pytest.mark.parametrize(("state", "line"), [
    ("held", "drawdown    : withheld (the unit path is held"),
    ("unknown", "drawdown    : unknown (no unit verdict this fire)"),
])
def test_the_board_renders_a_verdict_that_was_not_given(state, line):
    block = {"crypto_status": "ok", "drawdown_basis": "unit", "drawdown_state": state, "drawdown_pct": None,
             "drawdown_limit_pct": -20.0, "raw_drawdown_state": "unknown", "raw_drawdown_pct": None}
    text = "\n".join(board.render_combined(block))
    assert line in text and "raw NAV drawdown: unknown" in text


# --- the command ----------------------------------------------------------------------------------------------

@pytest.fixture
def terminal(monkeypatch, tmp_path):
    from scripts import holdings_board

    monkeypatch.setattr(store, "_repo_root", lambda: tmp_path)
    monkeypatch.setattr(holdings_board, "assert_not_foreign_root_run", lambda *a, **k: None)
    monkeypatch.setattr(holdings_board, "_interactive", lambda: True)
    return holdings_board


def test_the_command_shows_the_path_and_switches_on_the_typed_scope(monkeypatch, terminal, book, capsys):
    monkeypatch.setattr(terminal, "_answer", lambda _prompt: "no")
    assert terminal.main(["--unit-authority"]) != 0
    assert unit_authority.standing(book.dir) == unit_authority.OFF
    monkeypatch.setattr(terminal, "_answer", lambda _prompt: "unitized-v1")
    assert terminal.main(["--unit-authority"]) == 0
    out = capsys.readouterr().out
    assert "NAV/unit 104.50, -5.0% from its peak 110.00" in out and "set (unitized-v1)" in out
    assert unit_authority.standing(book.dir) == unit_authority.ON
    assert terminal.main(["--unit-authority"]) != 0                            # once


def test_the_command_refuses_without_a_terminal(monkeypatch, terminal, book):
    monkeypatch.setattr(terminal, "_interactive", lambda: False)
    monkeypatch.setattr(terminal, "_answer", lambda _prompt: pytest.fail("asked without a terminal"))
    assert terminal.main(["--unit-authority"]) != 0
    assert unit_authority.standing(book.dir) == unit_authority.OFF


def test_the_reset_command_moves_to_the_unit_peak_and_leaves_the_raw_files(terminal, switched):
    raw = switched.dir / combined.PEAK_FILENAME
    raw.write_text("{}", encoding="utf-8")
    assert terminal.main(["--reset-peak", "--reason", "withdrawal"]) != 0
    assert terminal.main(["--reset-peak", "--reason", "scope_migration"]) == 0
    assert raw.read_text(encoding="utf-8") == "{}"
    assert [r["reason"] for r in baseline_log.unit_rows(switched.dir) if r["event"] == "reset_requested"] == [
        "scope_migration"]
    assert baseline_log.raw_rows(switched.dir) == []


# --- the boundary ---------------------------------------------------------------------------------------------

def test_no_door_imports_the_authority():
    """The module holds NAV per unit and the units: the fire and Thomas's terminal command read it, no door does."""
    allowed = {"runtime/mvp_runtime/holdings/store.py", "scripts/holdings_board.py"}
    found = set()
    for path in [*(ROOT / "runtime").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and ((node.module or "").endswith("unit_authority")
                                                     or any(a.name == "unit_authority" for a in node.names)):
                found.add(path.relative_to(ROOT).as_posix())
    assert found == allowed


def test_the_ledger_still_verifies_after_everything(switched):
    switched.flow(16, 1_000_000)
    switched.point(16, 11_450_000)
    switched.judge(16)
    assert ledger(switched.dir)[-1]["event"] == cash_flows.EVENT_UNITS_CHANGED
    assert cash_flows.standing_problem(ledger(switched.dir), cash_flows.load_state(switched.dir)) is None
