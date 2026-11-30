"""The yarn game's UI: the counter, the status fallback, the Settings switch,
and the walkthrough checkbox."""
import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor

from tokitty import theme as T
from tokitty.customize import Customization
from tokitty.qt.pane import QtPane
from tokitty.qt.widget import TokittyQtWidget
from tokitty.settings import load_settings
from tokitty.yarn_game import BALL_COLORS, NOTICE_SECONDS, announce_unlocks

pytestmark = pytest.mark.qt

STILL = T.CatStyle(wander=False)


def make(qapp, homes=("inside",), theme=None, label="claude-personal"):
    customs = [Customization(cat_home=h, label=label) for h in homes]
    widget = TokittyQtWidget(theme or T.Theme(cat=STILL), customs, len(customs))
    widget.anim.stop()
    for pane in widget.panes:
        pane.render("content", 34, 61, "9:00 PM", "Mon", "7d", None, None, False,
                    projection_text="sys has room")
    return widget


def spy_text(widget):
    """Record every (text, rect) the card paints."""
    seen = []
    real = widget._text

    def record(p, color, rect, flags, text, halo=False):
        seen.append((text, QRectF(rect)))
        real(p, color, rect, flags, text, halo)

    widget._text = record
    return seen


def count_ball_pixels(widget, color="#7a2e44"):
    image = widget.grab().toImage()
    want = QColor(color).rgb()
    return sum(1 for y in range(image.height()) for x in range(image.width())
               if image.pixel(x, y) == want)


@pytest.mark.parametrize("homes", [("inside",), ("inside_right",)])
def test_counter_paints_the_ball_and_the_formatted_total(qapp, homes):
    widget = make(qapp, homes)
    widget.panes[0].set_yarn(184302)
    seen = spy_text(widget)
    # Every sprite colour the ball is drawn in, outline included.
    assert count_ball_pixels(widget) > 0
    assert "184,302" in [t for t, _ in seen]
    # The ball sits at the start of the account-label row.
    layout = widget._layout_for("limits", homes[0])
    row = layout["account_label"]
    image = widget.grab().toImage()
    ox, oy = widget.window_layout.pane_origins[0]
    outline = QColor(BALL_COLORS["x"]).rgb()
    xs = [x for x in range(image.width()) for y in range(int(oy + row.y), int(oy + row.y + row.h))
          if image.pixel(x, y) == outline]
    assert xs and min(xs) >= ox + row.x - 8
    assert max(xs) <= ox + row.x + 16 + 8


def test_no_total_paints_no_counter_and_keeps_the_label(qapp):
    widget = make(qapp)
    seen = spy_text(widget)
    assert count_ball_pixels(widget) == 0
    assert [t for t, _ in seen if t == "claude-personal"]
    assert not any("," in t for t, _ in seen)


def test_label_starts_after_the_counter(qapp):
    # A short label: the test font is wider than Segoe UI and would elide a long one.
    widget = make(qapp, label="work")
    widget.panes[0].set_yarn(184302)
    seen = spy_text(widget)
    widget.grab()
    rects = dict(seen)
    counter, label = rects["184,302"], rects["work"]
    assert label.left() >= counter.right() + 8 - 0.01
    row = widget._layout_for("limits", "inside")["account_label"]
    assert label.right() <= row.x + row.w + 0.01


def test_a_long_label_is_elided_instead_of_overlapping(qapp):
    widget = make(qapp, label="a-very-long-account-label-that-cannot-fit-the-row")
    widget.panes[0].set_yarn(184302)
    seen = spy_text(widget)
    widget.grab()
    rects = {t: r for t, r in seen}
    counter = rects["184,302"]
    label = [(t, r) for t, r in seen if t.startswith("a-very")][0]
    assert label[0].endswith("…") and label[1].left() >= counter.right() + 8 - 0.01


def test_set_yarn_repaints_only_on_change(qapp):
    pane = QtPane()
    calls = []
    pane.on_change = lambda: calls.append(1)
    pane.set_yarn(5)
    pane.set_yarn(5)
    pane.set_yarn(None)
    assert len(calls) == 2


def test_other_panes_never_show_the_counter(qapp):
    widget = make(qapp, ("inside", "inside"))
    widget.panes[0].set_yarn(12)
    assert widget.panes[1].yarn_total is None


# ---- status fallback ------------------------------------------------------

class Clock:
    def __init__(self):
        self.ms = 1000

    def __call__(self):
        return self.ms


def test_declined_notify_shows_the_message_for_eight_seconds():
    clock = Clock()
    pane = QtPane(clock=clock)
    pane.status_text = "sys has room"
    repaints = []
    pane.on_change = lambda: repaints.append(1)
    message = announce_unlocks(["night_owl"], lambda title, msg: False)
    assert message == "Unlocked: Night owl"
    pane.show_notice(message, NOTICE_SECONDS)
    assert pane.status_shown() == message
    clock.ms += 7999
    pane.expire_notice()
    assert pane.status_shown() == message
    clock.ms += 1
    n = len(repaints)
    pane.expire_notice()
    assert pane.status_shown() == "sys has room"
    assert len(repaints) == n + 1  # the lapse triggers its own repaint
    pane.expire_notice()
    assert len(repaints) == n + 1


def test_accepted_notify_leaves_the_status_alone():
    sent = []
    assert announce_unlocks(["night_owl"], lambda t, m: sent.append((t, m)) or True) is None
    assert sent == [("Tokitty", "Unlocked: Night owl")]
    assert announce_unlocks([], lambda t, m: sent.append(1)) is None
    assert len(sent) == 1


def test_models_view_status_is_overridden_too():
    from tokitty.usage_display import UsageRow, UsageView

    clock = Clock()
    pane = QtPane(clock=clock)
    pane.render_usage("content", UsageView(rows=(UsageRow("Opus", "$1", 50.0),),
                                           status_text="month", ramp_pct=None))
    pane.show_notice("hi", 8)
    assert pane.status_shown() == "hi"
    clock.ms += 8000
    assert pane.status_shown() == "month"


def test_notice_text_is_painted_on_the_card(qapp):
    widget = make(qapp)
    pane = widget.panes[0]
    pane.show_notice("Unlocked: Night owl", 8)
    seen = spy_text(widget)
    widget.grab()
    # Elided to the status row in a fallback font, so match the start.
    assert any(t.startswith("Unlocked") for t, _ in seen)


# ---- Settings switch ------------------------------------------------------

def test_switch_shows_toggles_and_reflects_the_real_state(make_world):
    from tokitty.qt.settings import YARN_DETAIL, SettingsWindow

    world = make_world()
    window = SettingsWindow.open(world.host, 0)
    toggle = window.tabs["general"].toggles["yarn"]
    assert "Local only" in YARN_DETAIL and "turn it on" in YARN_DETAIL
    assert toggle.get() is False
    toggle._clicked()
    assert toggle.get() is True
    assert world.usage_state["yarn"] is True
    assert load_settings(world.state_dir).yarn_enabled is True
    # A change made elsewhere (the tray, a restart) shows on the next refresh.
    world.usage_state["yarn"] = False
    world.host.notify_state_changed()
    assert toggle.get() is False


def test_switch_is_absent_without_the_seams(make_world):
    from tokitty.qt.settings import SettingsWindow

    world = make_world()
    world.host.yarn_enabled = None
    window = SettingsWindow.open(world.host, 0)
    assert "yarn" not in window.tabs["general"].toggles
