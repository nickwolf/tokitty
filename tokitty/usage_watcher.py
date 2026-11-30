"""Background rescanning of one account's transcripts, decoupled from the UI.

Shaped after ActivityWatcher on purpose: same start/stop/get_latest
contract, same injectable seams, same "resolution failure means run
without it, never a crash" philosophy. tick() on the GUI thread reads
get_latest() exactly the way it reads the activity watcher's.
"""
from __future__ import annotations

import sys
import threading
from datetime import datetime, timezone
from typing import Callable, Optional

from tokitty import yarn
from tokitty.usage_scan import (
    DEFAULT_WINDOW,
    STATUS_UNAVAILABLE,
    TranscriptScanner,
    UsageBreakdown,
    window_start,
)

SCAN_INTERVAL = 60.0


class UsageWatcher:
    """Owns a TranscriptScanner on a daemon thread and publishes immutable
    snapshots.

    The record store stays worker-owned and the lock is never held while
    scanning: each pass builds a fully detached UsageBreakdown of tuples
    and publishes it by swapping one reference. The GUI thread can then hold
    an older snapshot across ticks with no tearing, and the size of the
    dict behind it is irrelevant because the dict is never handed out.
    """

    def __init__(
        self,
        projects_dir,
        distro_name: Optional[str] = None,
        window: Callable[[], str] = lambda: DEFAULT_WINDOW,
        interval: float = SCAN_INTERVAL,
        list_running_distros_fn: Optional[Callable[[], list]] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
        sleep_fn: Optional[Callable[[float], bool]] = None,
        scanner_factory: Optional[Callable[..., TranscriptScanner]] = None,
        name: Optional[str] = None,
        state_dir=None,
        yarn_slug: Optional[str] = None,
        yarn_enabled: Callable[[], bool] = lambda: False,
    ):
        self._name = name
        self._state_dir = state_dir
        self._yarn_slug = yarn_slug
        self._yarn_enabled = yarn_enabled
        # Worker-thread only: this thread is the account file's one reader
        # and writer. Dropped when the game is switched off.
        self._yarn_ledger: Optional[yarn.AccountLedger] = None
        # Kept apart from the breakdown on purpose: rebuild_for_window and
        # _unavailable republish breakdowns and would wipe a view on them.
        self._yarn_view: Optional[yarn.AccountView] = None
        self._projects_dir = projects_dir
        self._distro_name = distro_name
        self._window = window
        self._interval = interval
        self._list_running_distros_fn = list_running_distros_fn or (lambda: [])
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        # A provider hands in its own reader (LedgerSource.make_scanner);
        # the default is the Claude Code one, which every caller used
        # before a second harness existed.
        factory = scanner_factory or (lambda now_fn: TranscriptScanner(projects_dir, now_fn=now_fn))
        self._scanner = factory(now_fn=self._now_fn)
        self._lock = threading.Lock()
        self._latest: Optional[UsageBreakdown] = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sleep_fn = sleep_fn or self._wake.wait

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name=self._name)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def request_refresh(self) -> None:
        self._wake.set()

    def get_latest(self) -> Optional[UsageBreakdown]:
        with self._lock:
            return self._latest

    def get_yarn_view(self) -> Optional[yarn.AccountView]:
        with self._lock:
            return self._yarn_view

    def _publish_yarn_view(self, view: Optional[yarn.AccountView]) -> None:
        with self._lock:
            self._yarn_view = view

    def rebuild_for_window(self) -> Optional[UsageBreakdown]:
        """Re-aggregate the retained records for the current window without
        rescanning. Switching windows is arithmetic, not I/O."""
        with self._lock:
            previous = self._latest
        if previous is None:
            return None
        try:
            snapshot = self._scanner.breakdown(
                self._window(), previous.status, previous.failed_files, previous.failed_rows
            )
        except Exception:
            # Runs on the GUI thread; pricing can raise here as well as in
            # the scan, and a window switch must not take the UI down.
            snapshot = self._unavailable()
        self._publish(snapshot)
        return snapshot

    def _publish(self, snapshot: UsageBreakdown) -> None:
        with self._lock:
            self._latest = snapshot

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            self._tick_once()
            if self._wake.is_set():
                continue
            self._sleep_fn(self._interval)

    def _unavailable(self) -> UsageBreakdown:
        window = self._window()
        now = self._now_fn()
        return UsageBreakdown(
            status=STATUS_UNAVAILABLE,
            window=window,
            window_start=window_start(window, now),
            scanned_at=now,
        )

    def _tick_once(self) -> None:
        if not self._projects_dir:
            self._publish(self._unavailable())
            return

        if self._distro_name is not None:
            # Same gate ActivityWatcher uses, and for the same reason:
            # touching a \\wsl.localhost path for a stopped distro silently
            # boots it, and a 60-second scanner would then hold it awake
            # indefinitely. A user has no way to connect that to tokitty,
            # which makes it a worse bug than the one this feature fixes.
            if self._distro_name not in self._list_running_distros_fn():
                self._publish(self._unavailable())
                return

        try:
            status, failed_files, failed_rows = self._scanner.scan()
            # Inside the guard too: building the breakdown prices every
            # row, and a price table that fails to load must cost the
            # pane its readout, not its worker thread.
            snapshot = self._scanner.breakdown(self._window(), status, failed_files, failed_rows)
        except Exception:
            # A scan must never take the thread down: a dead worker means a
            # pane frozen on a stale snapshot with nothing to explain it.
            self._publish(self._unavailable())
            return

        self._publish(snapshot)
        self._yarn_step()

    def _yarn_step(self) -> None:
        """Fold the scan just published into the yarn ledger. Only reached
        on the path that scanned, so a pass that did not scan keeps the last
        view."""
        if not (self._yarn_slug and self._state_dir):
            return
        # Its own guard: a yarn failure must cost neither the usage readout
        # (already published) nor the thread.
        try:
            if not self._yarn_enabled():
                self._yarn_ledger = None
                self._publish_yarn_view(None)
                return
            # The scanner takes its own now inside scan(); yarn.SETTLED_MARGIN
            # covers the gap between the two clocks.
            now = self._now_fn()
            if self._yarn_ledger is None:
                self._yarn_ledger = yarn.load_account(self._state_dir, self._yarn_slug)
            ledger, provisional = yarn.settle(self._yarn_ledger, self._scanner.occurrences(), now)
            # The file holds every retained message id (about 400 KB for a
            # heavy month), so an idle scan that changed nothing skips the write.
            if ledger != self._yarn_ledger:
                yarn.save_account(self._state_dir, self._yarn_slug, ledger)
            self._yarn_ledger = ledger
            self._publish_yarn_view(yarn.view(ledger, provisional))
        except Exception as exc:
            print(f"tokitty: yarn: {exc}", file=sys.stderr)
