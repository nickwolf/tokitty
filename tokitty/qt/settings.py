"""The Qt Settings window: a dark left rail over a stack of tabs.

One SettingsWindow per QApplication, opened
with SettingsWindow.open(host, pane_index). It owns no state: every control is
read from the getters the QtHost it is given carries, and every write goes
through the same seam the right-click menu uses, followed by
host.notify_state_changed() so every other view re-syncs.

GUI thread only: the one worker (the ntfy test) publishes into a Mailbox that
a QtPoller drains, and never touches a QObject.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Tuple

import PySide6
from PySide6.QtCore import Qt, qVersion
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QScrollArea, QWidget,
)

from tokitty.qt import macos
from tokitty import diagnostics, sprites, theme as T, uninstall
from tokitty.app_version import version_text
from tokitty.behaviour import PERSONALITIES
from tokitty.display import PROVIDER_SEPARATOR, bar_color
from tokitty.qt.kit import Kit, SpritePreview, hbox, set_text_color, text, vbox
from tokitty.qt.poller import QtPoller
from tokitty.settings_style import (
    BAD, BASE_HEIGHT, BASE_WIDTH, DIM_COLOR, FONT_BODY, FONT_MEDIUM, FONT_MONO,
    FONT_SMALL, GOOD, MUTED, WARN,
)
from tokitty.usage_items import USAGE_READOUT_ITEMS, USAGE_WINDOW_ITEMS, VIEW_MODE_ITEMS
from tokitty.worker_mailbox import Mailbox, run_worker

_instance: Optional["SettingsWindow"] = None

TABS = (
    ("general", "General"),
    ("updates", "Updates"),
    ("look", "Look"),
    ("theme", "Theme"),
    ("usage", "Usage"),
    ("accounts", "Accounts"),
    ("streamdock", "Stream Dock"),
)

_BUDGET_LABELS = {
    "24h": "Budget for the last 24 hours",
    "7d": "Budget for the last 7 days",
    "month": "Budget for this month",
}
_BUDGET_HINTS = {"24h": "last 24 hours", "7d": "last 7 days", "month": "this month"}

# (caption, customization field)
_COLOR_ROWS = (
    ("Card background", "card_bg"),
    ("Session bar", "session_bar"),
    ("Weekly bar", "weekly_bar"),
)

CAT_SPOT_LABELS = (("inside", "Left"), ("inside_right", "Right"), ("on_top", "On top"))

_TEXT_NAMES = (
    ("section_labels", "SESSION and WEEK labels"),
    ("percent", "Percentages"),
    ("reset", "Reset times"),
    ("status", "Status line"),
    ("account_label", "Account name"),
    ("model_rows", "Per-model rows"),
    ("cat_tags", "Cat tags"),
)

OPACITY_HINT = "You'll need to right-click where the widget is to get back here"

PRESET_LABELS = (("glass", "Glass"), ("minimal", "Minimal"), ("colour_blind", "Colour-blind safe"))
THEME_FILE_FILTER = "Theme files (*.json);;All files (*)"


DIAGNOSTICS_HINT = "For bug reports. Names, paths and tokens are left out."


def _copy_text(value: str) -> None:
    """Put text on the system clipboard. The one clipboard write; tests patch it."""
    QGuiApplication.clipboard().setText(value)


REMOVE_HINT = "Takes out the hooks, plugin and login entry, then quits."
PURGE_LABEL = "Also delete my settings (accounts, looks, theme)"


def _ask_removal(parent, plan) -> Optional[bool]:
    """List what Remove Tokitty will do and ask. The choice to also delete the
    settings, or None when cancelled. The one confirmation; tests patch it."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Remove Tokitty")
    box.setText("\n".join(uninstall.format_plan(plan)))
    box.setInformativeText(f"Your settings are kept in {plan.state_dir}.")
    purge = QCheckBox(PURGE_LABEL)
    box.setCheckBox(purge)
    remove = box.addButton("Remove and quit", QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.exec()
    return purge.isChecked() if box.clickedButton() is remove else None


def _show_removal_result(parent, outcomes) -> None:
    """Report each item, then the caller quits. The one result box; tests patch it."""
    lines = uninstall.format_outcomes(outcomes)
    if all(o.ok for o in outcomes):
        QMessageBox.information(
            parent, "Remove Tokitty",
            "Tokitty was removed. Restart any open Claude Code and Codex sessions.")
    else:
        QMessageBox.warning(parent, "Remove Tokitty", "Some items could not be removed:\n" + "\n".join(lines))


def _screen_facts() -> List[Tuple[int, int, float]]:
    """(width, height, pixel ratio) per screen: no names, models or serials."""
    return [(s.geometry().width(), s.geometry().height(), s.devicePixelRatio())
            for s in QGuiApplication.screens()]


def _hrow() -> Tuple[QWidget, QHBoxLayout]:
    row = QWidget()
    return row, hbox(row)


def _hint(message: str) -> QLabel:
    # Wraps: the page has no horizontal scrollbar, so one long line widens
    # the page past the window and clips every row on the right.
    label = text(message, color=MUTED, font=FONT_SMALL)
    label.setWordWrap(True)
    return label


class ColorRow(QFrame):
    """A swatch, the hex value and a Change... button on a raised strip."""

    def __init__(self, kit: Kit, caption: str, command: Callable[[], None]):
        super().__init__()
        self.setProperty("kit", "surface")
        self.setFixedHeight(32)
        row = hbox(self)
        row.setContentsMargins(11, 0, 6, 0)
        row.addWidget(text(caption, font=FONT_BODY))
        row.addStretch(1)
        self.swatch = QFrame()
        self.swatch.setFixedSize(14, 14)
        self.swatch.setAutoFillBackground(True)
        row.addWidget(self.swatch)
        row.addSpacing(8)
        self.value = text("", color=MUTED, font=FONT_MONO)
        row.addWidget(self.value)
        row.addSpacing(6)
        self.button = kit.button("Change…", "quiet", command, compact=True)
        row.addWidget(self.button)

    def set(self, color: Optional[str]) -> None:
        """Show a colour; None is the automatic one (the bar ramp's low end)."""
        shown = color or bar_color(0.0)
        palette = self.swatch.palette()
        palette.setColor(self.swatch.backgroundRole(), QColor(shown))
        self.swatch.setPalette(palette)
        self.value.setText(color.upper() if color else "AUTOMATIC")

    def shown(self) -> str:
        return self.swatch.palette().color(self.swatch.backgroundRole()).name()


class _Tab:
    """One page of the stack. build() once, refresh() whenever shown or
    state changes; refresh() only ever calls control.set()."""

    # A tab that fills the window's height itself takes no trailing stretch.
    fills = False

    def __init__(self, owner: "SettingsWindow"):
        self.owner = owner
        self.host = owner.host
        self.kit = owner.kit
        self.frame = QWidget()
        vbox(self.frame)
        self.build()
        if not self.fills:
            self.frame.layout().addStretch(1)

    def build(self) -> None:
        raise NotImplementedError

    def refresh(self) -> None:
        pass

    def commit(self) -> None:
        """Save any edit still sitting in an entry. Called before the pane or
        tab changes and when the window closes."""

    def close(self) -> None:
        """The window is going away: cancel any poll this tab scheduled."""

    def close_blocked(self) -> bool:
        """True while the window must stay open (an install is running)."""
        return False

    def write(self, action: Callable[[], None]) -> None:
        """Run a seam, then re-sync every view (this one included)."""
        action()
        self.host.notify_state_changed()

    def add(self, widget) -> None:
        self.kit.add(self.frame, widget)

    def card(self):
        card = self.kit.surface()
        self.add(card)
        return card

    def color_row(self, caption: str, command: Callable[[], None]) -> ColorRow:
        row = ColorRow(self.kit, caption, command)
        row.setContentsMargins(0, 0, 0, 0)
        self.add(row)
        self.frame.layout().addSpacing(3)
        return row


YARN_DETAIL = "Local only. Starts with this month's usage when you turn it on."


class GeneralTab(_Tab):
    def build(self) -> None:
        kit, host = self.kit, self.host
        kit.page_header(self.frame, "General", "The little things that make tokitty yours.")
        card = self.card()
        self.toggles: Dict[str, object] = {}

        def add(key, title, detail, on_change):
            toggle = kit.toggle(title, detail=detail, on_change=on_change)
            toggle.setContentsMargins(12, 2, 12, 2)
            kit.add(card, toggle)
            self.toggles[key] = toggle

        add("aot", "Always in front", "Keep panes above other windows",
            lambda _v: self.write(host.toggle_always_on_top))
        if (host.on_toggle_tray is not None and host.tray_enabled is not None
                and self._tray_available()):
            add("tray", "Show tray icon", "Quick access when panes are hidden",
                lambda _v: self.write(host.on_toggle_tray))
        if host.on_toggle_autostart is not None and host.autostart_enabled is not None:
            add("autostart", "Start at login", "Launch tokitty when you sign in",
                lambda _v: self.write(host.on_toggle_autostart))
        if host.on_toggle_surprise is not None and host.surprise_me is not None:
            add("surprise", "Surprise me", "New random cat look at every launch",
                lambda _v: self.write(host.on_toggle_surprise))
        if host.on_toggle_yarn is not None and host.yarn_enabled is not None:
            add("yarn", "Yarn game", YARN_DETAIL,
                lambda _v: self.write(host.on_toggle_yarn))
        self._build_diagnostics()
        self._build_remove()

    def _build_remove(self) -> None:
        self.remove_mailbox = Mailbox()
        self._remove_pending = False
        self.remove_poller = QtPoller(self.owner, self.remove_mailbox, self._on_remove_result,
                                      lambda: self._remove_pending)
        row, layout = _hrow()
        row.setContentsMargins(0, 10, 0, 0)
        self.remove_button = self.kit.button(
            "Remove Tokitty from this computer…", "danger", self._remove, compact=True)
        layout.addWidget(self.remove_button)
        layout.addSpacing(10)
        layout.addWidget(_hint(REMOVE_HINT), 1)
        self.remove_row = row
        row.setVisible(self.host.uninstall_finish is not None)
        self.add(row)

    def _remove(self) -> None:
        if self._remove_pending:
            return
        self._remove_pending = True
        state_dir = self.host.state_dir
        run_worker(self.remove_mailbox, "plan", lambda: uninstall.build_plan(state_dir))
        self.remove_poller.start()

    def _on_remove_result(self, tag: str, ok: bool, value) -> None:
        if tag == "plan":
            if not ok:
                self._remove_pending = False
                QMessageBox.warning(self.owner, "Remove Tokitty", f"Could not list what to remove: {value}")
                return
            purge = _ask_removal(self.owner, value)
            if purge is None:
                self._remove_pending = False
                return
            plan = uninstall.with_purge(value) if purge else value
            # The state directory goes after the app exits, not from here.
            run_worker(self.remove_mailbox, "run", lambda: (purge, uninstall.execute(plan, defer_purge=True)))
            return
        self._remove_pending = False
        if not ok:
            QMessageBox.warning(self.owner, "Remove Tokitty", f"Removal failed: {value}")
            return
        purge, outcomes = value
        _show_removal_result(self.owner, outcomes)
        self.host.uninstall_finish(purge)

    def _build_diagnostics(self) -> None:
        self.mailbox = Mailbox()
        self._pending = False
        self._screens: List[Tuple[int, int, float]] = []
        self.poller = QtPoller(self.owner, self.mailbox, self._on_report,
                               lambda: self._pending)
        row, layout = _hrow()
        row.setContentsMargins(0, 10, 0, 0)
        self.diagnostics_button = self.kit.button(
            "Copy diagnostics", "secondary", self._copy_diagnostics, compact=True)
        layout.addWidget(self.diagnostics_button)
        layout.addSpacing(10)
        self.diagnostics_hint = _hint(DIAGNOSTICS_HINT)
        layout.addWidget(self.diagnostics_hint, 1)
        self.add(row)

    def _set_diagnostics_hint(self, message: str, color: str = MUTED) -> None:
        self.diagnostics_hint.setText(message)
        set_text_color(self.diagnostics_hint, color)

    def _copy_diagnostics(self) -> None:
        if self._pending:
            return
        self._pending = True
        self._screens = _screen_facts()  # Qt objects stay on the GUI thread
        self._set_diagnostics_hint("Collecting…")
        state_dir = self.host.state_dir
        probe = getattr(self.host, "running_distros", None)

        def running(name: str) -> bool:
            return name.casefold() in {d.casefold() for d in probe()}

        run_worker(self.mailbox, "diagnostics",
                   lambda: diagnostics.read_state(state_dir, running if probe else None))
        self.poller.start()

    def _on_report(self, _tag: str, ok: bool, value) -> None:
        self._pending = False
        if not ok:
            self._set_diagnostics_hint("Could not collect diagnostics.", WARN)
            return
        report = diagnostics.build_report(
            facts=value, screens=self._screens, qt_version=qVersion(),
            pyside_version=PySide6.__version__, stderr_lines=diagnostics.stderr_tail())
        try:
            _copy_text(report)
        except Exception:
            self._set_diagnostics_hint("Could not copy to the clipboard.", WARN)
            return
        self._set_diagnostics_hint("Copied")

    def close(self) -> None:
        self.poller.cancel()
        self.remove_poller.cancel()

    def close_blocked(self) -> bool:
        return self._remove_pending

    def _tray_available(self) -> bool:
        available = self.host.tray_available
        return available is None or bool(available())

    def refresh(self) -> None:
        host = self.host
        self.toggles["aot"].set(host.always_on_top())
        if "tray" in self.toggles:
            # A tray that failed to start while this window was open goes.
            self.toggles["tray"].setVisible(self._tray_available())
        for key, getter in (("tray", host.tray_enabled), ("autostart", host.autostart_enabled),
                            ("surprise", host.surprise_me), ("yarn", host.yarn_enabled)):
            if key in self.toggles and getter is not None:
                self.toggles[key].set(getter())
        if not self._pending:
            self._set_diagnostics_hint(DIAGNOSTICS_HINT)


class LookTab(_Tab):
    def build(self) -> None:
        kit, host = self.kit, self.host
        kit.page_header(self.frame, "Look", "Give each pane its own personality.")
        picker, row = _hrow()
        picker.setContentsMargins(0, 0, 0, 11)
        row.addWidget(text("Editing", font=FONT_MEDIUM))
        row.addSpacing(10)
        self.pane_picker = kit.dropdown([], width=18, on_change=self.owner.pick_pane_by_name)
        row.addWidget(self.pane_picker)
        row.addStretch(1)
        if host.on_randomize is not None:
            row.addWidget(kit.button(
                "Randomize", "secondary", compact=True,
                command=lambda: self.write(lambda: host.on_randomize(self.owner.pane_index))))
        self.add(picker)

        upper, upper_row = _hrow()
        left = QWidget()
        left_col = vbox(left)
        upper_row.addWidget(left, 1)
        upper_row.addSpacing(10)
        upper_row.addWidget(self._build_preview(), 0, Qt.AlignmentFlag.AlignBottom)
        self.add(upper)

        caption = text("Name", color=MUTED, font=FONT_SMALL)
        caption.setContentsMargins(0, 0, 0, 4)
        left_col.addWidget(caption)
        name_row, name_layout = _hrow()
        # The harness tag the pane adds in a mixed window; not part of the name.
        self.name_hint = text("", color=MUTED)
        name_layout.addWidget(self.name_hint)
        holder, self.name_entry = kit.entry()
        holder.setContentsMargins(0, 0, 0, 0)
        name_layout.addWidget(holder, 1)
        left_col.addWidget(name_row)
        self._name_index: Optional[int] = None
        left_col.addSpacing(8)
        self.name_entry.editingFinished.connect(self._save_name)

        choices, choice_row = _hrow()
        self.colorway = self._choice(
            choice_row, "Colorway", list(sprites.COLORWAYS),
            lambda i, label: host.on_customization_changed(i, "colorway", self._colorway_ids.get(label, label)))
        self.pattern = self._choice(choice_row, "Pattern", list(sprites.PATTERNS),
                                    lambda i, name: host.on_customization_changed(i, "pattern", name))
        self.tail = self._choice(choice_row, "Tail", list(sprites.TAIL_STYLES),
                                 lambda i, name: host.on_customization_changed(i, "tail", name))
        self.eyes = self._choice(choice_row, "Eyes", list(sprites.EYE_COLORS),
                                 lambda i, name: host.on_customization_changed(i, "eyes", name))
        left_col.addWidget(choices)
        # The dropdown shows names; the pane stores ids. Rebuilt by refresh().
        self._colorway_ids: Dict[str, str] = {}
        make_row, make_layout = _hrow()
        make_row.setContentsMargins(0, 6, 0, 0)
        self.new_colorway_button = kit.button("New…", "secondary", lambda: self._edit_colorway(False),
                                              compact=True)
        self.edit_colorway_button = kit.button("Edit…", "secondary", lambda: self._edit_colorway(True),
                                               compact=True)
        make_layout.addWidget(self.new_colorway_button)
        make_layout.addSpacing(6)
        make_layout.addWidget(self.edit_colorway_button)
        make_layout.addSpacing(8)
        # Shown while a built-in is selected, so a greyed-out Edit… reads as
        # intended rather than broken.
        self.builtin_hint = text("Built-in colorways can't be changed.\nNew… starts from this one.",
                                 color=MUTED, font=FONT_SMALL)
        make_layout.addWidget(self.builtin_hint)
        make_layout.addStretch(1)
        left_col.addWidget(make_row)
        left_col.addSpacing(8)

        personality_row, personality_layout = _hrow()
        self.personality = self._choice(
            personality_layout, "Personality", list(PERSONALITIES),
            lambda i, name: host.on_customization_changed(i, "personality", name))
        left_col.addWidget(personality_row)
        left_col.addSpacing(8)

        sits = text("Cat sits", color=MUTED, font=FONT_SMALL)
        sits.setContentsMargins(0, 0, 0, 4)
        left_col.addWidget(sits)
        self.cat_sits = kit.segmented(
            CAT_SPOT_LABELS, on_change=lambda spot: self.write(
                lambda: host.on_customization_changed(self.owner.pane_index, "cat_home", spot)))
        left_col.addWidget(self.cat_sits)

        kit.section_header(self.frame, "Card colors", "Override the theme for this cat", top=14)
        self.color_rows: Dict[str, ColorRow] = {}
        for label, field in _COLOR_ROWS:
            self.color_rows[field] = self.color_row(
                label, lambda f=field, c=label: self._choose_color(f, c))
        self.reset_button = reset = kit.button(
            "Reset to preset", "quiet", compact=True,
            command=lambda: self.write(
                lambda: host.on_customization_changed(self.owner.pane_index, "reset", None)))
        reset_row, reset_layout = _hrow()
        reset_row.setContentsMargins(0, 5, 0, 0)
        reset_layout.addWidget(reset)
        reset_layout.addStretch(1)
        self.add(reset_row)

    def _choice(self, row_layout, caption: str, options, write_seam) -> object:
        box = QWidget()
        column = vbox(box)
        label = text(caption, color=MUTED, font=FONT_SMALL)
        label.setContentsMargins(0, 0, 0, 4)
        column.addWidget(label)
        dropdown = self.kit.dropdown(
            options, on_change=lambda name: self.write(
                lambda: write_seam(self.owner.pane_index, name)))
        column.addWidget(dropdown)
        row_layout.addWidget(box, 1)
        row_layout.addSpacing(6)
        return dropdown

    def _edit_colorway(self, edit: bool) -> None:
        """Open the colorway editor for this pane: Edit on its custom colorway,
        else New. The dialog writes through the host and refreshes this tab."""
        from tokitty.qt.colorway_editor import ColorwayEditor

        index = self.owner.pane_index
        cid = self._custom_id(index) if edit else None
        if edit and cid is None:
            return
        ColorwayEditor(self.owner, self.host, index, cid).exec()

    def _custom_id(self, index: int) -> Optional[str]:
        """The pane's colorway id when it is a stored custom one, else None."""
        cid = self.host.panes[index]._colorway
        return cid if sprites.is_custom_id(cid) and cid in self.host.colorway_store() else None

    def _refresh_colorways(self, current: str) -> None:
        """Refill the colorway dropdown (built-ins, then each custom by name)
        and show `current`; a dangling id shows as orange."""
        store = self.host.colorway_store()
        ids = {name: name for name in sprites.COLORWAYS}
        for cid in sprites.colorway_names():
            if cid in store:
                ids[store[cid]["name"]] = cid
        self._colorway_ids = ids
        labels = list(ids)
        if self.colorway.choices() != labels:
            self.colorway.set_choices(labels)
        label = next((name for name, cid in ids.items() if cid == current), "orange")
        self.colorway.set(label)

    def _build_preview(self) -> QFrame:
        frame = self.kit.surface()
        frame.setFixedSize(132, 116)
        layout = frame.layout()
        title = text("PANE PREVIEW", color=DIM_COLOR, font=FONT_SMALL)
        title.setContentsMargins(10, 8, 0, 0)
        layout.addWidget(title)
        self.preview: SpritePreview = self.kit.sprite_preview(sprites.resolve_palette())
        layout.addWidget(self.preview, 1, Qt.AlignmentFlag.AlignCenter)
        return frame

    def _choose_color(self, field: str, caption: str) -> None:
        index = self.owner.pane_index
        current = self.host.pane_color(index, field)
        chosen = QColorDialog.getColor(QColor(current) if current else QColor(), self.owner, caption)
        if chosen.isValid():
            self.write(lambda: self.host.on_customization_changed(index, field, chosen.name()))

    def _save_name(self) -> None:
        index = self.owner.pane_index
        raw, kind = self.host.pane_name(index)
        new = self.name_entry.text().strip()
        prefix = f"{kind}{PROVIDER_SEPARATOR}" if kind else ""
        if prefix and new.startswith(prefix):
            new = new[len(prefix):].strip()
        if new != raw:
            self.write(lambda: self.host.on_customization_changed(index, "label", new))
        # Show what is stored even though the entry still has focus.
        self.name_entry.setText(self.host.pane_name(index)[0])

    def commit(self) -> None:
        # Before the first refresh the entry is empty, not edited.
        if self._name_index is not None and self.name_entry.text().strip() != self.host.pane_name(self.owner.pane_index)[0]:
            self._save_name()

    def refresh(self) -> None:
        owner, host = self.owner, self.host
        index = owner.pane_index
        pane = host.panes[index]
        names = owner.pane_names()
        self.pane_picker.set_choices(names)
        self.pane_picker.set(names[index])
        raw, kind = host.pane_name(index)
        self.name_hint.setText(f"{kind}{PROVIDER_SEPARATOR}" if kind else "")
        self.name_hint.setVisible(bool(kind))
        # A pane switch always refills; an ordinary refresh must not clobber typing.
        if index != self._name_index or not self.name_entry.hasFocus():
            self.name_entry.setText(raw)
        self._name_index = index
        self._refresh_colorways(pane._colorway)
        editable = self._custom_id(index) is not None
        self.edit_colorway_button.setEnabled(editable)
        self.builtin_hint.setVisible(not editable)
        self.edit_colorway_button.setCursor(
            Qt.CursorShape.PointingHandCursor if editable else Qt.CursorShape.ArrowCursor)
        self.pattern.set(pane._pattern)
        self.tail.set(pane._tail)
        self.eyes.set(pane._eyes)
        self.personality.set(pane._personality)
        for _caption, field in _COLOR_ROWS:
            self.color_rows[field].set(host.pane_color(index, field))
        count = len(host.panes)
        # A saved home the pane cannot reach shows as what the widget draws.
        home = T.resolve_home(pane.customization.cat_home, index, count)
        self.cat_sits.set(home)
        self.cat_sits.items["on_top"].setVisible(T.resolve_home("on_top", index, count) == "on_top")
        self.preview.set_sprite(pane.palette, "content", T.placement(home).mirrored)


class UsageTab(_Tab):
    def build(self) -> None:
        kit, host = self.kit, self.host
        kit.page_header(self.frame, "Usage", "Choose what each pane tells you at a glance.")
        self.groups: Dict[str, tuple] = {}
        first = True
        for key, title, items, getter, setter in (
            ("view", "View", VIEW_MODE_ITEMS, host.view_mode, host.on_view_mode),
            ("window", "Usage window", USAGE_WINDOW_ITEMS, host.usage_window, host.on_usage_window),
            ("readout", "Readout", USAGE_READOUT_ITEMS, host.usage_readout, host.on_usage_readout),
        ):
            if getter is None or setter is None:
                continue
            kit.section_header(self.frame, title, top=0 if first else 13)
            first = False
            control = kit.segmented(items, on_change=lambda v, s=setter: self.write(lambda: s(v)))
            self.add(control)
            self.groups[key] = (control, getter)

        self.budget_hint = None
        self.has_notes = (host.usage_notes_enabled is not None and host.on_toggle_usage_notes is not None
                          and host.usage_note_threshold is not None
                          and host.set_usage_note_threshold is not None)
        if self.has_notes:
            self._build_notes(kit)
        self.has_budget = host.budget_for_pane is not None and host.set_budget_for_pane is not None
        if not self.has_budget:
            return
        header = kit.section_header(self.frame, "Budget", "Per pane", top=17)
        self.budget_hint = header.hint
        card = self.card()
        top, top_row = _hrow()
        top_row.setContentsMargins(12, 11, 12, 8)
        top_row.addWidget(text("Editing", font=FONT_MEDIUM))
        top_row.addSpacing(12)
        self.pane_picker = kit.dropdown([], width=17, on_change=self.owner.pick_pane_by_name)
        top_row.addWidget(self.pane_picker)
        top_row.addStretch(1)
        kit.add(card, top)
        bottom, bottom_row = _hrow()
        bottom_row.setContentsMargins(12, 0, 12, 5)
        self.budget_label = text("")
        bottom_row.addWidget(self.budget_label)
        bottom_row.addStretch(1)
        bottom_row.addWidget(text("$", color=MUTED))
        bottom_row.addSpacing(5)
        self.budget_holder, self.budget_entry = kit.entry(width=9)
        bottom_row.addWidget(self.budget_holder)
        kit.add(card, bottom)
        self.budget_entry.editingFinished.connect(self._save_budget)
        self.budget_error = text("", color=BAD, font=FONT_SMALL)
        self.budget_error.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.budget_error.setContentsMargins(12, 0, 12, 10)
        kit.add(card, self.budget_error)

    def _entry_row(self, card, caption: str, width: int, *, secret: bool = False,
                   top: int = 0):
        row, layout = _hrow()
        layout.setContentsMargins(12, top, 12, 5)
        layout.addWidget(text(caption))
        layout.addStretch(1)
        holder, entry = self.kit.entry(width=width)
        if secret:
            entry.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(holder)
        self.kit.add(card, row)
        error = text("", color=BAD, font=FONT_SMALL)
        error.setAlignment(Qt.AlignmentFlag.AlignRight)
        error.setContentsMargins(12, 0, 12, 0)
        self.kit.add(card, error)
        return holder, entry, error

    def _build_notes(self, kit) -> None:
        host = self.host
        kit.section_header(self.frame, "Usage alerts", top=17)
        card = self.card()
        self.note_entries: Dict[str, tuple] = {}
        for kind, caption in (("session", "Session %"), ("weekly", "Weekly %")):
            holder, entry, error = self._entry_row(card, caption, 6, top=8 if kind == "session" else 0)
            entry.editingFinished.connect(lambda k=kind: self._save_note_threshold(k))
            self.note_entries[kind] = (holder, entry, error)
        self.notes_toggle = kit.toggle(
            "Tell Claude Code sessions",
            detail="Tells running Claude Code sessions when usage passes these levels.",
            on_change=lambda _v: self.write(host.on_toggle_usage_notes))
        self.notes_toggle.setContentsMargins(12, 2, 12, 4)
        kit.add(card, self.notes_toggle)
        self.has_ntfy = all(seam is not None for seam in (
            host.ntfy_enabled, host.on_toggle_ntfy, host.ntfy_value, host.set_ntfy_value))
        if self.has_ntfy:
            self._build_ntfy(kit, card)

    def _build_ntfy(self, kit, card) -> None:
        host = self.host
        self.ntfy_toggle = kit.toggle(
            "Send to ntfy",
            detail="Pushes a notification when usage passes these levels.",
            on_change=lambda _v: self.write(host.on_toggle_ntfy))
        self.ntfy_toggle.setContentsMargins(12, 2, 12, 4)
        kit.add(card, self.ntfy_toggle)
        self.ntfy_entries: Dict[str, tuple] = {}
        for field, caption, secret in (("url", "Server", False), ("topic", "Topic", False),
                                       ("token", "Access token", True)):
            holder, entry, error = self._entry_row(card, caption, 30, secret=secret)
            entry.editingFinished.connect(lambda f=field: self._save_ntfy(f))
            self.ntfy_entries[field] = (holder, entry, error)
        row, layout = _hrow()
        layout.setContentsMargins(12, 0, 12, 10)
        self.ntfy_test_button = kit.button("Send test", "secondary", self._send_ntfy_test,
                                           compact=True)
        layout.addWidget(self.ntfy_test_button)
        layout.addSpacing(10)
        self.ntfy_result = text("", color=MUTED, font=FONT_SMALL)
        layout.addWidget(self.ntfy_result)
        layout.addStretch(1)
        kit.add(card, row)
        self._ntfy_testing = False
        self.ntfy_mailbox = Mailbox()
        self.ntfy_poller = QtPoller(self.owner, self.ntfy_mailbox, self._on_ntfy_result,
                                    lambda: self._ntfy_testing)

    def close(self) -> None:
        if getattr(self, "has_ntfy", False):
            self.ntfy_poller.cancel()

    def _save_ntfy(self, field: str) -> bool:
        """Save one ntfy entry if it changed. True when the entry is valid."""
        holder, entry, error_label = self.ntfy_entries[field]
        if entry.text().strip() == self.host.ntfy_value(field):
            error = None
        else:
            error = self.host.set_ntfy_value(field, entry.text())
            if error is None:
                self.host.notify_state_changed()
        error_label.setText(error or "")
        self.kit.set_entry_error(holder, error is not None)
        return error is None

    def _send_ntfy_test(self) -> None:
        if self._ntfy_testing or self.host.send_ntfy_test is None:
            return
        if not all([self._save_ntfy(f) for f in self.ntfy_entries]):
            return
        self._ntfy_testing = True
        self.ntfy_result.setText("Sending...")
        set_text_color(self.ntfy_result, MUTED)
        run_worker(self.ntfy_mailbox, "ntfy-test", self.host.send_ntfy_test)
        self.ntfy_poller.start()

    def _on_ntfy_result(self, _tag: str, ok: bool, value) -> None:
        self._ntfy_testing = False
        error = value if ok else str(value)
        if error:
            self.ntfy_result.setText(str(error))
            set_text_color(self.ntfy_result, BAD)
        else:
            self.ntfy_result.setText("Sent")
            set_text_color(self.ntfy_result, GOOD)

    def _save_note_threshold(self, kind: str) -> None:
        holder, entry, error_label = self.note_entries[kind]
        if entry.text().strip() == str(self.host.usage_note_threshold(kind)):
            error = None
        else:
            error = self.host.set_usage_note_threshold(kind, entry.text())
            if error is None:
                self.host.notify_state_changed()
        error_label.setText(error or "")
        self.kit.set_entry_error(holder, error is not None)

    def _budget_text(self) -> str:
        current = self.host.budget_for_pane(self.owner.pane_index)
        return "" if current is None else f"{current:g}"

    def _save_budget(self) -> None:
        if self.budget_entry.text().strip() == self._budget_text():
            self._show_budget_error(None)
            return
        index = self.owner.pane_index
        error = self.host.set_budget_for_pane(index, self.budget_entry.text())
        self._show_budget_error(error)
        if error is None:
            self.host.notify_state_changed()

    def _show_budget_error(self, error: Optional[str]) -> None:
        self.budget_error.setText(error or "")
        self.kit.set_entry_error(self.budget_holder, error is not None)

    def refresh(self) -> None:
        host = self.host
        for control, getter in self.groups.values():
            control.set(getter())
        if self.has_notes:
            self.notes_toggle.set(host.usage_notes_enabled())
            for kind, (_holder, entry, _error) in self.note_entries.items():
                if not entry.hasFocus():
                    entry.setText(str(host.usage_note_threshold(kind)))
            if self.has_ntfy:
                self.ntfy_toggle.set(host.ntfy_enabled())
                for field, (_holder, entry, _error) in self.ntfy_entries.items():
                    if not entry.hasFocus():
                        entry.setText(host.ntfy_value(field))
        if not self.has_budget:
            return
        owner = self.owner
        names = owner.pane_names()
        self.pane_picker.set_choices(names)
        self.pane_picker.set(names[owner.pane_index])
        window_key = host.usage_window() if host.usage_window else "7d"
        self.budget_label.setText(_BUDGET_LABELS.get(window_key, "Budget"))
        if self.budget_hint is not None:
            self.budget_hint.setText(f"Per pane · {_BUDGET_HINTS.get(window_key, '')}")
        if not self.budget_entry.hasFocus():
            self.budget_entry.setText(self._budget_text())
            self._show_budget_error(None)


class ThemeTab(_Tab):
    """The global theme (theme.json), applied to the widget live. Each edit
    changes one key of the current theme's dict and lets theme.py say whether
    it would survive load_theme; a refused value is marked and not saved."""

    def build(self) -> None:
        kit = self.kit
        kit.page_header(self.frame, "Theme", "How every pane looks. Applies to all of them.")
        self.entries: Dict[Tuple[str, str], object] = {}   # (section, key) -> error holder
        self.controls: Dict[Tuple[str, str], object] = {}  # (section, key) -> control with set()
        self.show_toggles: Dict[str, object] = {}

        kit.section_header(self.frame, "Presets", "Each sets only its own options, so they combine",
                           top=0)
        preset_row, preset_layout = _hrow()
        preset_layout.setSpacing(6)
        self.preset_buttons = {}
        for name, caption in PRESET_LABELS:
            button = kit.button(caption, "secondary", compact=True,
                                command=lambda n=name: self.write(
                                    lambda: self.host.set_theme(T.apply_preset(self.host.theme(), n))))
            preset_layout.addWidget(button)
            self.preset_buttons[name] = button
        preset_layout.addStretch(1)
        self.add(preset_row)
        share_row, share_layout = _hrow()
        share_layout.setSpacing(6)
        share_row.setContentsMargins(0, 6, 0, 0)
        self.import_button = kit.button("Import…", "secondary", self._import, compact=True)
        self.export_button = kit.button("Export…", "secondary", self._export, compact=True)
        share_layout.addWidget(self.import_button)
        share_layout.addWidget(self.export_button)
        share_layout.addStretch(1)
        self.add(share_row)
        self.share_hint = text("", color=DIM_COLOR, font=FONT_SMALL)
        self.share_hint.setWordWrap(True)
        self.share_hint.setContentsMargins(0, 4, 0, 0)
        self.share_hint.setVisible(False)
        self.add(self.share_hint)

        kit.section_header(self.frame, "Card", top=14)
        self.design = kit.segmented(
            [("refined", "Refined"), ("classic", "Classic")],
            on_change=lambda v: self.write(
                lambda: self.host.set_theme(T.apply_design(self.host.theme(), v))))
        self.add(self.design)
        hint = text("Card style sets the card, bar and text colours below; the other settings stay.",
                    color=DIM_COLOR, font=FONT_SMALL)
        hint.setContentsMargins(0, 4, 0, 6)
        self.add(hint)
        self.opacity = kit.segmented(
            [(str(n), "Invisible" if n == 0 else f"{n}%") for n in range(0, 101, 10)],
            on_change=lambda v: self._edit("card", "opacity", int(v)), compact=True)
        self.add(self.opacity)
        self.opacity_hint = text(OPACITY_HINT, color=WARN, font=FONT_SMALL)
        self.opacity_hint.setContentsMargins(0, 4, 0, 0)
        self.add(self.opacity_hint)
        self.frame.layout().addSpacing(6)
        self._color("card", "background", "Background")
        self._number("card", "radius", "Corner radius", 0, 16)
        self._number("card", "border_width", "Border width", 0, 3)
        self._color("card", "border_color", "Border colour")

        kit.section_header(self.frame, "Bars", top=14)
        self.layout_choice = kit.segmented(
            [("beside_cat", "Beside the cat"), ("full_width", "Full width")],
            on_change=lambda v: self._edit("bars", "layout", v))
        self.add(self.layout_choice)
        hint = text("Full width only applies to cards whose cat sits outside.",
                    color=DIM_COLOR, font=FONT_SMALL)
        hint.setContentsMargins(0, 4, 0, 6)
        self.add(hint)
        self.shape = kit.segmented([("flat", "Flat"), ("rounded", "Rounded")],
                                   on_change=lambda v: self._edit("bars", "shape", v))
        self.add(self.shape)
        self.frame.layout().addSpacing(6)
        self._number("bars", "height", "Height", 4, 10)
        for key, caption in (("track", "Track"), ("low", "Low"), ("mid", "Mid"),
                             ("high", "High"), ("neutral", "Neutral")):
            self._color("bars", key, caption)
        self._number("bars", "mid_at", "Mid from", 0, 100, suffix="%")
        self._number("bars", "high_at", "High from", 0, 100, suffix="%")
        self.notches_toggle = kit.toggle(
            "Notches at Mid from and High from", compact=True,
            on_change=lambda on: self._edit("bars", "notches", on))
        self.notches_toggle.setContentsMargins(12, 4, 12, 4)
        kit.add(self.card(), self.notches_toggle)

        kit.section_header(self.frame, "Text", top=14)
        self._color("text", "foreground", "Text")
        self._color("text", "dim", "Dim")
        kit.section_header(self.frame, "Show", top=8)
        card = self.card()
        for element, name in _TEXT_NAMES:
            toggle = kit.toggle(name, compact=True,
                                on_change=lambda on, e=element: self._set_shown(e, on))
            toggle.setContentsMargins(12, 4, 12, 4)
            kit.add(card, toggle)
            self.show_toggles[element] = toggle
        kit.section_header(self.frame, "Cat", top=10)
        self.shadow_toggle = kit.toggle(
            "Cat shadow", compact=True, on_change=lambda on: self._edit("cat", "shadow", on))
        self.shadow_toggle.setContentsMargins(12, 4, 12, 4)
        self.wander_toggle = kit.toggle(
            "Cat wanders", compact=True, on_change=lambda on: self._edit("cat", "wander", on))
        self.wander_toggle.setContentsMargins(12, 4, 12, 4)
        self.time_of_day_toggle = kit.toggle(
            "Follows the clock", compact=True,
            on_change=lambda on: self._edit("cat", "time_of_day", on))
        self.time_of_day_toggle.setContentsMargins(12, 4, 12, 4)
        card = self.card()
        kit.add(card, self.shadow_toggle)
        kit.add(card, self.wander_toggle)
        kit.add(card, self.time_of_day_toggle)
        kit.section_header(self.frame, "Outline", "Helps text over a see-through card", top=10)
        self.halo = kit.segmented([("off", "Off"), ("auto", "Auto"), ("on", "On")],
                                  on_change=lambda v: self._edit("text", "halo", v))
        self.add(self.halo)
        self.frame.layout().addSpacing(6)
        self._number("text", "halo_below", "Auto below", 0, 100, suffix="%")

        reset_row, reset_layout = _hrow()
        reset_row.setContentsMargins(0, 14, 0, 0)
        self.reset_button = kit.button(
            "Reset theme", "danger", compact=True,
            command=lambda: self.write(lambda: self.host.set_theme(T.Theme())))
        reset_layout.addWidget(self.reset_button)
        reset_layout.addStretch(1)
        self.add(reset_row)

    # -- rows --------------------------------------------------------------

    def _color(self, section: str, key: str, caption: str) -> None:
        row = self.color_row(caption, lambda: self._choose_color(section, key, caption))
        self.controls[(section, key)] = row

    def _number(self, section: str, key: str, caption: str, lo: int, hi: int, *,
                suffix: str = "") -> None:
        holder, spin = self.kit.spin(lo, hi, suffix=suffix,
                                     on_change=lambda v: self._edit(section, key, v))
        card = self.kit.surface(rows=False)
        card.setFixedHeight(36)
        row = hbox(card)
        row.setContentsMargins(11, 0, 11, 0)
        row.addWidget(text(caption, font=FONT_BODY))
        row.addStretch(1)
        row.addWidget(holder)
        self.add(card)
        self.frame.layout().addSpacing(3)
        self.entries[(section, key)] = holder
        self.controls[(section, key)] = spin

    def _choose_color(self, section: str, key: str, caption: str) -> None:
        current = getattr(getattr(self.host.theme(), section), key)
        chosen = QColorDialog.getColor(QColor(current), self.owner, caption)
        if chosen.isValid():
            self._edit(section, key, chosen.name())

    def _set_shown(self, element: str, on: bool) -> None:
        shown = set(self.host.theme().text.show)
        shown.add(element) if on else shown.discard(element)
        # Sorted, as theme_to_dict writes it.
        self._edit("text", "show", sorted(shown))

    # -- sharing -----------------------------------------------------------

    def _say(self, message: str, color: str) -> None:
        self.share_hint.setText(message)
        set_text_color(self.share_hint, color)
        self.share_hint.setVisible(True)

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self.owner, "Import theme", "", THEME_FILE_FILTER)
        if not path:
            return
        try:
            theme, bad = T.import_theme(path, self.host.theme())
        except T.ThemeFileError as exc:
            self._say(str(exc), BAD)
            return
        self.write(lambda: self.host.set_theme(theme))
        if bad:
            self._say("Imported. These were not valid and use the default: "
                      + ", ".join(sorted(bad)), WARN)
        else:
            self._say("Imported", GOOD)

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self.owner, "Export theme", "tokitty-theme.json",
                                              THEME_FILE_FILTER)
        if not path:
            return
        try:
            T.export_theme(path, self.host.theme())
        except OSError as exc:
            self._say(f"Could not save the theme: {exc}", BAD)
            return
        self._say("Exported. The cat settings stay out of the file.", GOOD)

    # -- edits -------------------------------------------------------------

    def _edit(self, section: str, key: str, value) -> bool:
        """Change one key of the current theme. True when it was saved."""
        current = self.host.theme()
        raw = T.theme_to_dict(current)
        raw[section][key] = value
        bad = T.rejected_fields(raw, current)
        if f"{section}.{key}" in bad:
            # Every refused field is marked (Mid from and High from together)
            # and the old value stays.
            for name in bad:
                holder = self.entries.get(tuple(name.split(".", 1)))
                if holder is not None:
                    self.kit.set_entry_error(holder, True)
            return False
        for holder in self.entries.values():
            self.kit.set_entry_error(holder, False)
        self.write(lambda: self.host.set_theme(T.theme_from_dict(raw, current)))
        return True

    def refresh(self) -> None:
        theme = self.host.theme()
        self.design.set(theme.card.design)
        self.opacity.set(str(theme.card.opacity))
        self.opacity_hint.setVisible(theme.card.opacity == 0)
        self.layout_choice.set(theme.bars.layout)
        self.shape.set(theme.bars.shape)
        self.halo.set(theme.text.halo)
        for (section, key), control in self.controls.items():
            value = getattr(getattr(theme, section), key)
            if isinstance(control, ColorRow):
                control.set(value)
            elif not control.hasFocus():
                control.set(value)
        for element, toggle in self.show_toggles.items():
            toggle.set(element in theme.text.show)
        self.shadow_toggle.set(theme.cat.shadow)
        self.wander_toggle.set(theme.cat.wander)
        self.time_of_day_toggle.set(theme.cat.time_of_day)
        self.notches_toggle.set(theme.bars.notches)
        for holder in self.entries.values():
            self.kit.set_entry_error(holder, False)


def has_update_controls(host) -> bool:
    """The Updates tab shows only where the host wires the update seams."""
    return host.update_check_enabled is not None or host.on_check_updates is not None


def _tab_classes() -> Dict[str, type]:
    # Imported here because these tabs subclass _Tab from this module.
    from tokitty.qt.settings_accounts import AccountsTab
    from tokitty.qt.settings_streamdock import StreamDockTab
    from tokitty.qt.settings_updates import UpdatesTab

    return {
        "general": GeneralTab,
        "updates": UpdatesTab,
        "look": LookTab,
        "theme": ThemeTab,
        "usage": UsageTab,
        "accounts": AccountsTab,
        "streamdock": StreamDockTab,
    }


class SettingsWindow(QWidget):
    """The Settings window. Use SettingsWindow.open(), never the constructor."""

    @classmethod
    def open(cls, host, pane_index: Optional[int] = None, tab: Optional[str] = None) -> "SettingsWindow":
        """Open the window, or raise the one already open. `pane_index` None
        keeps the open window's pane; `tab` is a key of TABS to show."""
        global _instance
        existing = _instance
        if existing is not None and existing.alive() and existing.host is host:
            if pane_index is not None:
                existing.set_pane(pane_index)
            existing.select_tab(tab)
            existing.raise_window()
            return existing
        if existing is not None:
            existing.close()
            if not existing._closed:
                # An install holds it open: use that window.
                existing.select_tab(tab)
                existing.raise_window()
                return existing
        instance = _instance = cls(host, pane_index or 0)
        instance.select_tab(tab)
        instance.raise_window()
        return instance

    def __init__(self, host, pane_index: int = 0):
        super().__init__()
        self.host = host
        self.kit = Kit()
        self.pane_index = self._clamp(pane_index)
        self._names: List[str] = []
        self._closed = False
        self.kit.style_window(self)
        # A press on a NoFocus child (dropdown, rail, blank frame) then takes
        # focus off an entry, so its editingFinished fires before the click acts.
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setWindowTitle("Tokitty: Settings")
        self.setMinimumSize(BASE_WIDTH, BASE_HEIGHT)
        # Parentless, so it follows the widget's Always in front itself.
        host.register_window(self)

        shell = hbox(self)
        self._tab_keys = [(key, title) for key, title in TABS
                          if key != "updates" or has_update_controls(host)]
        self.rail = self.kit.rail(self._tab_keys, version_text(), on_select=self._show)
        shell.addWidget(self.rail)
        body = QWidget()
        body_col = vbox(body)
        body_col.setContentsMargins(20, 18, 20, 12)
        shell.addWidget(body, 1)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.verticalScrollBar().setProperty("kit", "thin")
        self._stack = QWidget()
        vbox(self._stack)
        self.scroll.setWidget(self._stack)
        # setWidget turns the fill on, which would paint the system colour
        # over the window's.
        self._stack.setAutoFillBackground(False)
        body_col.addWidget(self.scroll, 1)

        self.footer = QWidget()
        footer_col = vbox(self.footer)
        rule = QFrame()
        rule.setProperty("kit", "rule")
        rule.setFixedHeight(1)
        footer_col.addWidget(rule)
        footer_col.addSpacing(9)
        footer_row, row = _hrow()
        row.addWidget(text("Changes apply immediately", font=FONT_SMALL, color=DIM_COLOR))
        row.addStretch(1)
        row.addWidget(self.kit.button("Close", "secondary", self.close, compact=True))
        footer_col.addWidget(footer_row)
        body_col.addWidget(self.footer)

        classes = _tab_classes()
        self.tabs = {key: classes[key](self) for key, _title in self._tab_keys}
        for tab in self.tabs.values():
            tab.frame.setVisible(False)
            self._stack.layout().addWidget(tab.frame)
        self.resize(BASE_WIDTH, self._look_tab_height())
        self.current = "general"
        self._show(self.current)
        host.settings_refresh = self.refresh

    def _look_tab_height(self) -> int:
        """The base height, grown to show the whole Look tab. Taller tabs
        (Theme, Accounts) scroll rather than open the window most of a screen
        tall (Nick, 2026-10-12). Capped to the screen, and the window stays
        resizable either way."""
        chrome = 18 + 12 + self.footer.sizeHint().height()
        needed = chrome + self.tabs["look"].frame.sizeHint().height()
        screen = self.screen()
        cap = screen.availableGeometry().height() - 80 if screen is not None else needed
        return max(BASE_HEIGHT, min(needed, cap))

    # -- shell ---------------------------------------------------------------

    def _commit(self) -> None:
        for tab in self.tabs.values():
            tab.commit()

    def _show(self, key: str) -> None:
        self._commit()
        self.current = key
        self.rail.paint(key)
        for tab_key, tab in self.tabs.items():
            tab.frame.setVisible(tab_key == key)
        self.scroll.verticalScrollBar().setValue(0)
        self.refresh()

    def select_tab(self, key: Optional[str]) -> None:
        if key in self.tabs:
            self._show(key)

    # -- panes ---------------------------------------------------------------

    def _clamp(self, index: int) -> int:
        count = len(self.host.panes)
        return min(max(int(index or 0), 0), max(count - 1, 0))

    def pane_names(self) -> List[str]:
        names = [pane._label or f"Cat {i + 1}" for i, pane in enumerate(self.host.panes)]
        seen = {n for n in names if names.count(n) == 1}
        out = [n if n in seen else f"{n} ({i + 1})" for i, n in enumerate(names)]
        self._names = out
        return out

    def pick_pane_by_name(self, name: str) -> None:
        names = self.pane_names()
        if name in names:
            self.set_pane(names.index(name))

    def set_pane(self, index: int) -> None:
        self._commit()
        self.pane_index = self._clamp(index)
        self.refresh()

    def panes_changing(self) -> None:
        """The panes are about to be replaced (#166): save any edit while its
        index still names the pane it was typed for."""
        self._commit()

    def panes_changed(self) -> None:
        """The panes were replaced. Keep the index in range, without a commit:
        it may now name a different pane. The owner refreshes."""
        self.pane_index = self._clamp(self.pane_index)
        look = self.tabs.get("look")
        if look is not None:
            # Refill the name even if the entry has focus: it was another pane's.
            look._name_index = None

    @staticmethod
    def open_for(host) -> Optional["SettingsWindow"]:
        """The open window showing `host`'s panes, if any."""
        existing = _instance
        if existing is not None and existing.alive() and existing.host is host:
            return existing
        return None

    # -- lifecycle -----------------------------------------------------------

    def alive(self) -> bool:
        return not self._closed

    def raise_window(self) -> None:
        """Bring it up in front: show, lift and ask for focus. The stay-on-top
        hint (host.register_window) is what keeps it above a topmost widget."""
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        macos.activate_app()
        self.raise_()
        self.activateWindow()

    def refresh(self) -> None:
        """Re-read every control from the getters. Writes nothing."""
        if not self.alive():
            return
        for tab in self.tabs.values():
            tab.refresh()

    def closeEvent(self, event) -> None:
        if any(tab.close_blocked() for tab in self.tabs.values()):
            event.ignore()
            return
        self._commit()
        self._release()
        super().closeEvent(event)

    def _release(self) -> None:
        global _instance
        if self._closed:
            return
        self._closed = True
        for tab in self.tabs.values():
            tab.close()
        if self.host.settings_refresh == self.refresh:
            self.host.settings_refresh = None
        self.host.forget_window(self)
        if _instance is self:
            _instance = None

