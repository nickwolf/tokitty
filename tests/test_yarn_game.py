from datetime import datetime, timezone
from pathlib import Path

import pytest

from tokitty import yarn, yarn_game
from tokitty.yarn import AccountView, DayTotals
from tokitty.yarn_game import YarnGame, set_yarn_enabled, step_yarn, unlock_message

NOW = datetime(2026, 9, 8, 12, 0, tzinfo=timezone.utc)
WEEK = datetime(2026, 9, 14, 12, 0, tzinfo=timezone.utc)


class _Usage:
    def __init__(self, view=None):
        self.view = view
        self.refreshed = 0

    def get_yarn_view(self):
        return self.view

    def request_refresh(self):
        self.refreshed += 1


def _view(output=1000):
    return AccountView({"2026-09-08": DayTotals(output, output)}, frozenset({"opus"}), {})


def _unit(key="a", view=None, poll=None):
    return {"key": key, "usage": _Usage(view), "yarn_poll": poll}


@pytest.fixture
def saves(monkeypatch):
    calls = []
    real = yarn.save_global
    monkeypatch.setattr(yarn, "save_global", lambda d, s: calls.append(1) or real(d, s))
    return calls


def test_off_returns_nothing_and_writes_nothing(tmp_path, saves):
    game = YarnGame(tmp_path)
    assert step_yarn(game, [_unit(view=_view())], {"yarn": False}, NOW) == (None, [])
    assert not (tmp_path / "yarn").exists()
    assert saves == []


def test_same_views_award_once_and_do_not_rewrite(tmp_path, saves):
    game = YarnGame(tmp_path)
    units = [_unit(view=_view())]
    on = {"yarn": True}
    total, unlocked = step_yarn(game, units, on, NOW)
    assert total > 0 and "first_yarn" in unlocked
    writes = len(saves)
    path = tmp_path / "yarn" / yarn.GLOBAL_FILENAME
    mtime = path.stat().st_mtime_ns
    for _ in range(5):
        assert step_yarn(game, units, on, NOW) == (total, [])
    assert len(saves) == writes
    assert path.stat().st_mtime_ns == mtime


def test_an_equal_republished_view_applies_but_does_not_write(tmp_path, saves):
    game = YarnGame(tmp_path)
    unit = _unit(view=_view())
    on = {"yarn": True}
    step_yarn(game, [unit], on, NOW)
    writes = len(saves)
    unit["usage"].view = _view()
    assert step_yarn(game, [unit], on, NOW)[1] == []
    assert len(saves) == writes


def test_new_output_awards_more(tmp_path):
    game = YarnGame(tmp_path)
    unit = _unit(view=_view(1000))
    first, _ = step_yarn(game, [unit], {"yarn": True}, NOW)
    unit["usage"].view = _view(5000)
    second, _ = step_yarn(game, [unit], {"yarn": True}, NOW)
    assert second > first


def test_observe_limits_runs_once_per_fresh_poll(tmp_path, monkeypatch):
    calls = []
    real = yarn.observe_limits
    monkeypatch.setattr(yarn, "observe_limits", lambda *a: calls.append(a) or real(*a))
    game = YarnGame(tmp_path)
    unit = _unit(poll=(50.0, WEEK, False, False, True))
    on = {"yarn": True}
    step_yarn(game, [unit], on, NOW)
    unit["yarn_poll"] = None
    for _ in range(3):
        step_yarn(game, [unit], on, NOW)
    assert len(calls) == 1
    assert game.state.recoveries == 1
    assert yarn.load_global(tmp_path).recoveries == 1


def test_enabled_at_is_set_once(tmp_path):
    game = YarnGame(tmp_path)
    step_yarn(game, [], {"yarn": True}, NOW)
    first = yarn.load_global(tmp_path).enabled_at
    assert first == NOW.isoformat()
    step_yarn(game, [], {"yarn": True}, datetime(2026, 9, 9, tzinfo=timezone.utc))
    assert yarn.load_global(tmp_path).enabled_at == first


def test_off_then_on_reloads_from_disk(tmp_path):
    game = YarnGame(tmp_path)
    step_yarn(game, [_unit(view=_view())], {"yarn": True}, NOW)
    assert step_yarn(game, [], {"yarn": False}, NOW) == (None, [])
    total, unlocked = step_yarn(game, [_unit(view=_view())], {"yarn": True}, NOW)
    assert total > 0 and unlocked == []


def test_set_yarn_enabled_flips_the_flag_and_wakes_every_watcher():
    state = {"yarn": False}
    units = [_unit("a"), _unit("b")]
    set_yarn_enabled(state, units, True)
    assert state["yarn"] is True
    assert [u["usage"].refreshed for u in units] == [1, 1]
    set_yarn_enabled(state, units, False)
    assert state["yarn"] is False
    assert [u["usage"].refreshed for u in units] == [2, 2]


def test_unlock_message_formats():
    assert unlock_message(["night_owl"]) == "Unlocked: Night owl"
    assert unlock_message(["night_owl", "first_yarn", "burn_1m"]) == (
        "3 unlocked: Night owl, First yarn, 1M tokens"
    )


def test_every_achievement_has_a_title_without_dashes():
    ids = {"first_yarn", "perfect_week", "clean_streak_4", "nine_lives", "night_owl"}
    ids |= {a for a, _ in yarn.COLLECTOR_IDS} | set(yarn.BURN_IDS)
    assert ids == set(yarn_game.TITLES)
    assert all("—" not in t for t in yarn_game.TITLES.values())


def test_a_locked_file_at_launch_does_not_reset_the_total(tmp_path, monkeypatch):
    yarn.save_global(tmp_path, yarn.GlobalState(enabled_at="2026-01-01T00:00:00+00:00", yarn=500.0))
    game = YarnGame(tmp_path)
    with monkeypatch.context() as patch:
        def locked(self, *args, **kwargs):
            raise PermissionError("locked")

        patch.setattr(Path, "read_text", locked)
        with pytest.raises(PermissionError):
            step_yarn(game, [_unit()], {"yarn": True}, NOW)
    assert step_yarn(game, [_unit()], {"yarn": True}, NOW) == (500, [])
    assert yarn.load_global(tmp_path).yarn == 500.0


def test_a_failed_save_keeps_the_unlocks_and_is_retried(tmp_path, monkeypatch):
    game = YarnGame(tmp_path)
    step_yarn(game, [_unit()], {"yarn": True}, NOW)
    with monkeypatch.context() as patch:
        def locked(*args):
            raise PermissionError("locked")

        patch.setattr(yarn, "save_global", locked)
        total, unlocked = step_yarn(game, [_unit(view=_view())], {"yarn": True}, NOW)
    assert "first_yarn" in unlocked
    assert yarn.load_global(tmp_path).yarn == 0
    # The next scan republishes an equal view, which changes nothing by itself.
    assert step_yarn(game, [_unit(view=_view())], {"yarn": True}, NOW) == (total, [])
    assert "first_yarn" in yarn.load_global(tmp_path).unlocked
