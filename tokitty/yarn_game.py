"""The toolkit-free side of the yarn game: the holder the tick drives and the
display strings. The per-account ledgers live on each UsageWatcher's worker
thread; this runs on the UI thread and only folds their published views and
the fresh limit polls into the one global file.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from tokitty import yarn

TITLES: Dict[str, str] = {
    "first_yarn": "First yarn",
    "collector_2": "Collector II",
    "collector_3": "Collector III",
    "collector_4": "Collector IV",
    "perfect_week": "Perfect week",
    "clean_streak_4": "Clean streak",
    "nine_lives": "Nine lives",
    "night_owl": "Night owl",
    "burn_1m": "1M tokens",
    "burn_10m": "10M tokens",
    "burn_100m": "100M tokens",
    "burn_1b": "1B tokens",
}


# The counter's ball: 8 by 8 cells drawn at BALL_CELL px, in the cat's cell
# style. x outline, h highlight, a and b the two winds, t the loose end.
BALL = (
    "..xxxx..",
    ".xhaabx.",
    "xhabbabx",
    "xabbabbx",
    "xbbabbax",
    "xbabbaax",
    ".xbaabx.",
    "..xxxxtt",
)
BALL_COLORS = {"x": "#7a2e44", "h": "#f6b8c6", "a": "#e07a92", "b": "#c4506c", "t": "#c4506c"}
BALL_CELL = 2
BALL_SIZE = len(BALL) * BALL_CELL
# How long an unlock notice owns the status line when the tray cannot show it.
NOTICE_SECONDS = 8.0


def announce_unlocks(ids: List[str], notify) -> Optional[str]:
    """Send the unlock message through notify(title, message). Returns the
    message when it still needs showing somewhere (notify declined: macOS, no
    tray icon), else None."""
    if not ids:
        return None
    message = unlock_message(ids)
    return None if notify("Tokitty", message) else message


def achievement_title(achievement_id: str) -> str:
    return TITLES.get(achievement_id, achievement_id)


def unlock_message(ids: List[str]) -> str:
    titles = [achievement_title(a) for a in ids]
    if len(titles) == 1:
        return f"Unlocked: {titles[0]}"
    return f"{len(titles)} unlocked: {', '.join(titles)}"


@dataclass
class YarnGame:
    state_dir: object
    state: Optional[yarn.GlobalState] = None
    # slug -> the view object last handed to apply. Identity is the change
    # signal: a watcher publishes a new object only when it settled something.
    seen_views: Dict[str, object] = field(default_factory=dict)
    total: Optional[int] = None
    # Set when the cached total is stale: state or views changed.
    dirty: bool = True
    # The last save failed. Retried when there is next input, about once a
    # minute, rather than on every tick.
    unsaved: bool = False


def _save(game: YarnGame) -> None:
    """A failed save must not raise: the state has already moved on, and the
    caller still has to show the unlocks it earned."""
    try:
        yarn.save_global(game.state_dir, game.state)
        game.unsaved = False
    except OSError as exc:
        game.unsaved = True
        print(f"tokitty: yarn: could not save: {exc}", file=sys.stderr)


def step_yarn(game: YarnGame, units: List[dict], usage_state: dict, now) -> Tuple[Optional[int], List[str]]:
    """One tick of the game: (the total to show, or None when off; the ids
    unlocked this tick). Runs every 500 ms, so it only does work, and only
    writes global.json, when there is new input."""
    if not usage_state.get("yarn"):
        # Off touches nothing. Drop the cached view of the world so a later
        # re-enable reloads from disk and starts from what is there.
        game.state = None
        game.seen_views = {}
        game.total = None
        game.dirty = True
        game.unsaved = False
        return None, []

    if game.state is None:
        game.state = yarn.load_global(game.state_dir)
        game.dirty = True
    if not game.state.enabled_at:
        game.state.enabled_at = now.isoformat()
        _save(game)

    views = {}
    for unit in units:
        view = unit["usage"].get_yarn_view()
        if view is not None:
            views[unit["key"]] = view

    unlocked: List[str] = []
    before = game.state
    consumed = False

    if any(views.get(slug) is not game.seen_views.get(slug) for slug in views.keys() | game.seen_views.keys()):
        game.state, fresh = yarn.apply(game.state, views, now)
        unlocked += fresh
        game.seen_views = dict(views)
        consumed = True

    for unit in units:
        poll = unit.get("yarn_poll")
        if poll is not None:
            game.state, fresh = yarn.observe_limits(game.state, unit["key"], *poll, now)
            unlocked += fresh
            consumed = True

    if consumed:
        # A watcher republishes an equal view every scan, so most consumed
        # input changes nothing: skip the write then.
        if game.unsaved or game.state != before:
            _save(game)
        game.dirty = True
    if game.dirty:
        game.total = yarn.display_total(game.state, views, now)
        game.dirty = False
    return game.total, unlocked


def set_yarn_enabled(usage_state: dict, units: List[dict], enabled: bool) -> None:
    """What the settings toggle calls. The flag is read by every watcher's
    worker thread; the refresh makes a switch-on backfill now instead of at
    the next 60 second scan, and a switch-off drop the views promptly."""
    usage_state["yarn"] = bool(enabled)
    for unit in units:
        unit["usage"].request_refresh()
