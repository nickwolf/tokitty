import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tokitty.usage_scan import BillingRecord, Occurrence, retention_start
from tokitty.yarn import (
    AccountLedger,
    AccountView,
    DayTotals,
    GlobalState,
    apply,
    display_total,
    load_account,
    load_global,
    multiplier,
    observe_limits,
    save_account,
    save_global,
    settle,
    view,
)

NOW = datetime(2026, 9, 8, 12, 0, tzinfo=timezone.utc)
UTC6 = timezone(timedelta(hours=-6))
OLD = NOW - timedelta(hours=2)


def occ(key="a", ts=OLD, out=100, model="claude-opus-5", inp=10, cr=500, w5=0, w1=0):
    rec = BillingRecord(model, ts, inp, out, cr, w5, w1)
    return Occurrence(key, ts, (rec,))


def settled_ledger(*occs, now=NOW, tz=None):
    ledger, _ = settle(AccountLedger(), list(occs), now, tz)
    ledger, _ = settle(ledger, list(occs), now, tz)
    return ledger


def views_of(**by_slug):
    """slug -> (date, output) or list of them."""
    out = {}
    for slug, rows in by_slug.items():
        if isinstance(rows, tuple):
            rows = [rows]
        out[slug] = AccountView(
            {d: DayTotals(n, n) for d, n in rows}, frozenset(), {}
        )
    return out


def apply_at(state, views, now=NOW):
    return apply(state, views, now, timezone.utc)


# ---- scoring -------------------------------------------------------------

@pytest.mark.parametrize("n,expected", [(258_942, 508), (64_735, 254), (1_035_768, 1017)])
def test_sqrt_curve(n, expected):
    state, _ = apply_at(GlobalState(), views_of(a=("2026-09-08", n)))
    assert math.floor(state.yarn) == expected == math.floor(math.sqrt(n))


def test_combined_root_not_per_account():
    state, _ = apply_at(
        GlobalState(), views_of(a=("2026-09-08", 100), b=("2026-09-08", 300))
    )
    assert state.yarn == pytest.approx(math.sqrt(400))
    assert state.yarn != pytest.approx(math.sqrt(100) + math.sqrt(300))


def test_apply_idempotent():
    v = views_of(a=("2026-09-08", 10_000))
    s1, _ = apply_at(GlobalState(), v)
    s2, unlocked = apply_at(s1, v)
    assert s2.yarn == s1.yarn
    assert unlocked == []


def test_incremental_award_is_difference():
    s1, _ = apply_at(GlobalState(), views_of(a=("2026-09-08", 100)))
    s2, _ = apply_at(s1, views_of(a=("2026-09-08", 400)))
    # first apply backfills at m=0 (10); first_yarn then lifts the next one to 1.05
    assert s2.yarn == pytest.approx(10.0 + 10.0 * 1.05)


# ---- settle --------------------------------------------------------------

def test_first_call_provisional_second_settles():
    ledger, prov = settle(AccountLedger(), [occ()], NOW, timezone.utc)
    assert ledger.days == {} and prov == {"2026-09-08": 100}
    ledger, prov = settle(ledger, [occ()], NOW, timezone.utc)
    assert ledger.days["2026-09-08"] == DayTotals(100, 110, False)
    assert prov == {} and "a" in ledger.settled and "a" not in ledger.pending
    assert ledger.families == {"opus"}


def test_changed_between_calls_stays_pending():
    ledger, _ = settle(AccountLedger(), [occ(out=100)], NOW, timezone.utc)
    ledger, prov = settle(ledger, [occ(out=150)], NOW, timezone.utc)
    assert ledger.days == {} and prov == {"2026-09-08": 150}
    ledger, _ = settle(ledger, [occ(out=150)], NOW, timezone.utc)
    assert ledger.days["2026-09-08"].output == 150


def test_shrinking_rewrite_settles_smaller_value():
    ledger, _ = settle(AccountLedger(), [occ(out=500)], NOW, timezone.utc)
    ledger, _ = settle(ledger, [occ(out=200)], NOW, timezone.utc)
    ledger, _ = settle(ledger, [occ(out=200)], NOW, timezone.utc)
    assert ledger.days["2026-09-08"].output == 200


def test_young_occurrence_stays_provisional():
    young = occ(ts=NOW - timedelta(minutes=29))
    ledger, _ = settle(AccountLedger(), [young], NOW, timezone.utc)
    ledger, prov = settle(ledger, [young], NOW, timezone.utc)
    assert ledger.days == {} and prov == {"2026-09-08": 100}
    ledger, _ = settle(ledger, [young], NOW + timedelta(minutes=1), timezone.utc)
    assert ledger.days["2026-09-08"].output == 100


def test_settled_key_not_counted_again_when_changed():
    ledger = settled_ledger(occ(out=100))
    for _ in range(2):
        ledger, prov = settle(ledger, [occ(out=999)], NOW, timezone.utc)
        assert prov == {}
    assert ledger.days["2026-09-08"].output == 100


def test_message_copied_into_two_files_counts_once():
    copies = [occ(out=100), occ(out=40)]
    for order in (copies, copies[::-1]):
        ledger, prov = settle(AccountLedger(), order, NOW, timezone.utc)
        assert prov == {"2026-09-08": 100}
        ledger, prov = settle(ledger, order, NOW, timezone.utc)
        assert prov == {}
        assert ledger.pending == {}
        assert ledger.days["2026-09-08"].output == 100


def test_pending_dropped_when_absent():
    ledger, _ = settle(AccountLedger(), [occ()], NOW, timezone.utc)
    ledger, _ = settle(ledger, [], NOW, timezone.utc)
    assert ledger.pending == {}


def test_local_date_bucketing_and_night_flag():
    # 23:30 local on the 7th is 05:30 UTC on the 8th
    late = datetime(2026, 9, 8, 5, 30, tzinfo=timezone.utc)
    two_am = datetime(2026, 9, 8, 8, 0, tzinfo=timezone.utc)  # 02:00 local
    noon = datetime(2026, 9, 8, 18, 0, tzinfo=timezone.utc)  # 12:00 local
    ledger = settled_ledger(
        occ("late", late), occ("night", two_am, out=7), tz=UTC6
    )
    assert ledger.days["2026-09-07"].output == 100
    assert ledger.days["2026-09-07"].night is False
    assert ledger.days["2026-09-08"] == DayTotals(7, 17, True)
    day = settled_ledger(occ("noon", noon), now=NOW + timedelta(hours=8), tz=UTC6)
    assert day.days["2026-09-08"].night is False


def test_families_ignore_non_claude_and_zero_output():
    ledger = settled_ledger(
        occ("1", model="<synthetic>"),
        occ("2", model="<advisor-unknown>"),
        occ("3", model="claude-sonnet-5"),
        occ("4", model="claude-haiku-5", out=0),
    )
    assert ledger.families == {"sonnet"}


def test_burn_excludes_cache_reads():
    ledger = settled_ledger(occ(inp=1, out=2, cr=1000, w5=3, w1=4))
    assert ledger.days["2026-09-08"].burn == 1 + 2 + 3 + 4


def test_compaction_drops_settled_keys_keeps_days():
    ancient = NOW - timedelta(days=90)
    ledger = settled_ledger(occ("old", ancient), occ("new"))
    assert "old" not in ledger.settled and "new" in ledger.settled
    assert ancient < retention_start(NOW, timezone.utc)
    assert ledger.days[ancient.date().isoformat()].output == 100



def test_settled_key_kept_a_day_past_retention():
    # A key the scanner pruned at a slightly earlier `now` may still be
    # presented; dropping it at exactly retention_start would count it twice.
    edge = retention_start(NOW, timezone.utc) - timedelta(hours=1)
    ledger = settled_ledger(occ("edge", edge), tz=timezone.utc)
    assert "edge" in ledger.settled
    ledger, _ = settle(ledger, [occ("edge", edge)], NOW, timezone.utc)
    ledger, _ = settle(ledger, [occ("edge", edge)], NOW, timezone.utc)
    assert ledger.days[edge.date().isoformat()].output == 100

# ---- restart -------------------------------------------------------------

def test_account_round_trip_no_double_count(tmp_path):
    first, _ = settle(AccountLedger(), [occ()], NOW, timezone.utc)
    save_account(tmp_path, "main", first)
    loaded = load_account(tmp_path, "main")
    assert loaded == first
    second, _ = settle(loaded, [occ()], NOW, timezone.utc)
    save_account(tmp_path, "main", second)
    third, _ = settle(load_account(tmp_path, "main"), [occ()], NOW, timezone.utc)
    assert third.days["2026-09-08"].output == 100


def test_global_round_trip_then_apply_awards_nothing(tmp_path):
    v = views_of(a=("2026-09-08", 10_000))
    state, _ = apply_at(GlobalState(enabled_at="x"), v)
    save_global(tmp_path, state)
    loaded = load_global(tmp_path)
    assert loaded == state
    again, unlocked = apply_at(loaded, v)
    assert again.yarn == state.yarn and unlocked == []


# ---- multiplier and backfill ----------------------------------------------

def test_multiplier_excludes_burn_ids():
    s = GlobalState(unlocked={"first_yarn": "t", "night_owl": "t", "burn_1m": "t", "burn_1b": "t"})
    assert multiplier(s) == pytest.approx(0.10)


def test_unlock_does_not_boost_triggering_output():
    s = GlobalState(backfilled={"a"})
    s, unlocked = apply_at(s, views_of(a=("2026-09-08", 10_000)))
    assert "first_yarn" in unlocked
    assert s.yarn == pytest.approx(100.0)
    s, _ = apply_at(s, views_of(a=("2026-09-08", 40_000)))
    assert s.yarn == pytest.approx(100.0 + 100.0 * 1.05)


def test_backfill_uses_zero_multiplier_even_when_it_unlocks():
    v = {
        "a": AccountView(
            {"2026-09-08": DayTotals(10_000, 2_000_000, False)},
            frozenset({"opus", "sonnet"}),
            {},
        )
    }
    s, unlocked = apply_at(GlobalState(), v)
    assert {"first_yarn", "collector_2", "burn_1m"} <= set(unlocked)
    assert s.yarn == pytest.approx(100.0)
    assert s.backfilled == {"a"}
    # a later increment on the backfilled slug uses the real multiplier
    v2 = {"a": AccountView({"2026-09-08": DayTotals(40_000, 2_000_000, False)}, frozenset(), {})}
    s2, _ = apply_at(s, v2)
    assert s2.yarn == pytest.approx(100.0 + 100.0 * (1 + 0.10))


def test_backfill_and_live_slug_mixed_on_one_date():
    s = GlobalState(backfilled={"live"}, unlocked={"first_yarn": "t"})
    v = views_of(old=("2026-09-08", 100), live=("2026-09-08", 300))
    s, _ = apply_at(s, v)
    # old first at m=0: sqrt(100)=10; live next at 1.05: (sqrt(400)-10)*1.05
    assert s.yarn == pytest.approx(10 + 10 * 1.05)


def test_prune_applied_rows_and_no_reaward():
    s = GlobalState(backfilled={"a"})
    v = views_of(a=[("2026-09-08", 100), ("2026-01-01", 100)])
    s, _ = apply_at(s, v)
    assert list(s.applied["a"]) == ["2026-09-08"]
    again, _ = apply_at(s, v)
    assert again.yarn == s.yarn


# ---- scanner achievements --------------------------------------------------

def _scan(families=(), days=None):
    v = {"a": AccountView(days or {}, frozenset(families), {})}
    return apply_at(GlobalState(backfilled={"a"}), v)[1]


def test_first_yarn_threshold():
    assert "first_yarn" not in _scan()
    assert "first_yarn" in _scan(days={"2026-09-08": DayTotals(1, 1, False)})


@pytest.mark.parametrize(
    "fams,expected",
    [(["opus"], []), (["opus", "sonnet"], ["collector_2"]),
     (["opus", "sonnet", "haiku"], ["collector_2", "collector_3"]),
     (["opus", "sonnet", "haiku", "fable"], ["collector_2", "collector_3", "collector_4"])],
)
def test_collectors(fams, expected):
    assert [a for a in _scan(families=fams) if a.startswith("collector")] == expected


def test_night_owl_needs_five_distinct_dates_across_accounts():
    def nights(n, start=1):
        return {f"2026-09-0{i}": DayTotals(0, 0, True) for i in range(start, start + n)}

    assert "night_owl" not in _scan(days=nights(4))
    assert "night_owl" in _scan(days=nights(5))
    split = {
        "a": AccountView(nights(3), frozenset(), {}),
        "b": AccountView(nights(3, 3), frozenset(), {}),  # overlaps on 3, total 5 distinct
    }
    assert "night_owl" in apply_at(GlobalState(), split)[1]
    same = {
        "a": AccountView(nights(4), frozenset(), {}),
        "b": AccountView(nights(4), frozenset(), {}),
    }
    assert "night_owl" not in apply_at(GlobalState(), same)[1]


@pytest.mark.parametrize(
    "burn,expected",
    [(999_999, []), (1_000_000, ["burn_1m"]), (10_000_000, ["burn_1m", "burn_10m"]),
     (99_999_999, ["burn_1m", "burn_10m"]),
     (100_000_000, ["burn_1m", "burn_10m", "burn_100m"]),
     (1_000_000_000, ["burn_1m", "burn_10m", "burn_100m", "burn_1b"])],
)
def test_burn_ladder_sums_accounts(burn, expected):
    half = burn // 2
    v = {
        "a": AccountView({"2026-09-01": DayTotals(0, half, False)}, frozenset(), {}),
        "b": AccountView({"2026-09-02": DayTotals(0, burn - half, False)}, frozenset(), {}),
    }
    got = [a for a in apply_at(GlobalState(), v)[1] if a.startswith("burn")]
    assert got == expected


# ---- limits ----------------------------------------------------------------

W1 = datetime(2026, 9, 10, 9, 0, tzinfo=timezone.utc)
WEEK = timedelta(days=7)


def poll(state, pct, resets, session=False, weekly=False, recovered=False, slug="a"):
    return observe_limits(state, slug, pct, resets, session, weekly, recovered, NOW)


def run_weeks(peaks, caps=()):
    """Poll a peak per week, then the next week's first poll."""
    s, got = GlobalState(), []
    s, _ = poll(s, 1, W1)
    for i, peak in enumerate(peaks):
        s, _ = poll(s, peak, W1 + WEEK * i, session=i in caps)
        s, new = poll(s, 2, W1 + WEEK * (i + 1))
        got += new
    return s, got


def test_perfect_week():
    assert run_weeks([92])[1] == ["perfect_week"]


@pytest.mark.parametrize("peak,caps", [(100, ()), (84, ()), (92, (0,))])
def test_not_perfect(peak, caps):
    assert "perfect_week" not in run_weeks([peak], caps)[1]


def test_weekly_cap_flag_blocks_perfect():
    s, _ = poll(GlobalState(), 1, W1)
    s, _ = poll(s, 92, W1, weekly=True)
    _, new = poll(s, 2, W1 + WEEK)
    assert new == []


def test_jitter_is_same_week():
    s, _ = poll(GlobalState(), 50, W1)
    s, new = poll(s, 92, W1 + timedelta(minutes=59))
    assert new == [] and s.limits["a"].peak == 92
    s, new = poll(s, 3, W1 + WEEK)
    assert new == ["perfect_week"]


def test_first_poll_only_initialises():
    s, new = poll(GlobalState(), 92, W1)
    assert new == [] and s.limits["a"].streak == 0 and s.limits["a"].peak == 92


def test_clean_streak_four_and_reset():
    _, got = run_weeks([10, 10, 10, 10])
    assert got == ["clean_streak_4"]
    s, got = run_weeks([10, 10, 10, 10, 10], caps=(1,))
    assert got == []
    assert s.limits["a"].streak == 3


def test_nine_lives():
    s = GlobalState()
    s, _ = poll(s, 1, W1)
    for i in range(8):
        s, new = poll(s, 1, W1, recovered=True)
        assert new == []
    s, new = poll(s, 1, W1, recovered=True)
    assert new == ["nine_lives"] and s.recoveries == 9


def test_none_weekly_data_is_noop():
    s = GlobalState()
    for pct, resets in ((None, W1), (50, None)):
        out, new = poll(s, pct, resets, recovered=True)
        assert out == s and new == [] and out.limits == {}


def test_observe_limits_does_not_mutate_input():
    s = GlobalState()
    poll(s, 50, W1, recovered=True)
    assert s == GlobalState()


# ---- display ----------------------------------------------------------------

def test_display_total_includes_provisional_without_mutating():
    state = GlobalState(backfilled={"a"})
    v = {"a": AccountView({"2026-09-08": DayTotals(100, 100, False)}, frozenset(), {"2026-09-08": 300})}
    before = GlobalState(backfilled={"a"})
    assert display_total(state, v, NOW, timezone.utc) == 20
    assert state == before


def test_display_total_with_settled_and_multiplier():
    state = GlobalState(backfilled={"a"}, unlocked={"first_yarn": "t"})
    v = {"a": AccountView({"2026-09-08": DayTotals(100, 100, False)}, frozenset(), {"2026-09-08": 300})}
    # settled 100 awarded at 1.05 by apply; provisional adds (20-10)*1.05
    assert display_total(state, v, NOW, timezone.utc) == math.floor(10.5 + 10.5)


# ---- tolerant loads and slugs ---------------------------------------------

def test_missing_file_gives_defaults(tmp_path):
    assert load_account(tmp_path, "x") == AccountLedger()
    assert load_global(tmp_path) == GlobalState()


@pytest.mark.parametrize(
    "text",
    ["not json", "[1, 2]", '{"yarn": "lots", "applied": 3, "unlocked": [], "limits": {"a": 5}, "recoveries": -2}'],
)
def test_bad_global_file_gives_defaults(tmp_path, text):
    (tmp_path / "yarn").mkdir()
    (tmp_path / "yarn" / "global.json").write_text(text)
    assert load_global(tmp_path) == GlobalState()


@pytest.mark.parametrize(
    "text",
    ["", "null", '{"pending": 3, "settled": {"k": 5, "j": "nope"}, "days": {"d": 1}, "families": "opus"}',
     '{"pending": {"k": "x", "j": ["t", [["m"]]]}}'],
)
def test_bad_account_file_gives_defaults(tmp_path, text):
    (tmp_path / "yarn").mkdir()
    (tmp_path / "yarn" / "a.json").write_text(text)
    assert load_account(tmp_path, "a") == AccountLedger()


@pytest.mark.parametrize("name, load", [("global", load_global), ("a", lambda d: load_account(d, "a"))])
def test_unreadable_file_raises_instead_of_loading_empty(tmp_path, monkeypatch, name, load):
    (tmp_path / "yarn").mkdir()
    (tmp_path / "yarn" / f"{name}.json").write_text("{}")

    def locked(self, *args, **kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "read_text", locked)
    with pytest.raises(PermissionError):
        load(tmp_path)


@pytest.mark.parametrize("raw", [b'{"yarn": 123', b"[1, 2]", b"\xff\xfe"])
def test_damaged_file_is_kept_aside(tmp_path, raw):
    path = tmp_path / "yarn" / "global.json"
    path.parent.mkdir()
    path.write_bytes(raw)
    assert load_global(tmp_path) == GlobalState()
    assert not path.exists()
    assert (path.parent / "global.json.bad").read_bytes() == raw


@pytest.mark.parametrize("slug", ["../../evil", "a/b", "..", "a\\b", "global", ""])
def test_slug_cannot_escape_yarn_dir(tmp_path, slug):
    save_account(tmp_path, slug, AccountLedger(families={"opus"}))
    files = list((tmp_path / "yarn").glob("*.json"))
    assert len(files) == 1
    assert files[0].name != "global.json"
    assert not list(tmp_path.glob("*.json"))
    assert load_account(tmp_path, slug).families == {"opus"}


def test_view_snapshot():
    ledger = settled_ledger(occ())
    v = view(ledger, {"2026-09-08": 5})
    assert v.days == ledger.days and v.families == frozenset({"opus"})
    assert v.provisional == {"2026-09-08": 5}
