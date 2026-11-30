import json
from datetime import datetime, timezone

from tokitty import yarn
from tokitty.usage_scan import STATUS_OK, STATUS_UNAVAILABLE
from tokitty.usage_watcher import UsageWatcher

NOW = datetime(2026, 9, 8, 12, 0, tzinfo=timezone.utc)


def transcript(root, output_tokens=20, ts=NOW):
    project = root / "-mnt-c-Tools"
    project.mkdir(parents=True, exist_ok=True)
    line = json.dumps(
        {
            "type": "assistant",
            "timestamp": ts.isoformat().replace("+00:00", "Z"),
            "message": {
                "id": "msg_1",
                "model": "claude-opus-5",
                "usage": {"input_tokens": 10, "output_tokens": output_tokens},
            },
        }
    )
    (project / "a.jsonl").write_text(line + "\n", encoding="utf-8")
    return root


def make(root, **kwargs):
    kwargs.setdefault("now_fn", lambda: NOW)
    return UsageWatcher(root, **kwargs)


def test_tick_publishes_a_breakdown(tmp_path):
    watcher = make(transcript(tmp_path))
    watcher._tick_once()
    latest = watcher.get_latest()
    assert latest.status == STATUS_OK
    assert latest.total_tokens == 30


def test_no_projects_dir_publishes_unavailable_not_empty(tmp_path):
    watcher = make(None)
    watcher._tick_once()
    assert watcher.get_latest().status == STATUS_UNAVAILABLE


def test_stopped_distro_is_never_touched(tmp_path):
    """Touching the UNC path for a stopped distro boots it, and a 60s
    scanner would then keep it awake indefinitely."""
    root = transcript(tmp_path)
    touched = []

    watcher = make(
        root,
        distro_name="Ubuntu",
        list_running_distros_fn=lambda: touched.append("probed") or [],
    )
    watcher._scanner.scan = lambda: (_ for _ in ()).throw(
        AssertionError("scanned a stopped distro")
    )

    watcher._tick_once()
    assert watcher.get_latest().status == STATUS_UNAVAILABLE
    assert touched == ["probed"]


def test_running_distro_is_scanned(tmp_path):
    watcher = make(
        transcript(tmp_path),
        distro_name="Ubuntu",
        list_running_distros_fn=lambda: ["Ubuntu"],
    )
    watcher._tick_once()
    assert watcher.get_latest().status == STATUS_OK


def test_a_raising_scan_does_not_kill_the_thread(tmp_path):
    watcher = make(transcript(tmp_path))
    watcher._scanner.scan = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    watcher._tick_once()
    assert watcher.get_latest().status == STATUS_UNAVAILABLE


def test_window_getter_is_read_per_tick(tmp_path):
    window = {"value": "7d"}
    watcher = make(transcript(tmp_path), window=lambda: window["value"])
    watcher._tick_once()
    assert watcher.get_latest().window == "7d"

    window["value"] = "24h"
    watcher._tick_once()
    assert watcher.get_latest().window == "24h"


def test_rebuild_for_window_reaggregates_without_rescanning(tmp_path):
    window = {"value": "7d"}
    watcher = make(transcript(tmp_path), window=lambda: window["value"])
    watcher._tick_once()

    watcher._scanner.scan = lambda: (_ for _ in ()).throw(
        AssertionError("rescanned on a window switch")
    )
    window["value"] = "24h"
    rebuilt = watcher.rebuild_for_window()
    assert rebuilt.window == "24h"
    assert rebuilt.total_tokens == 30


def test_rebuild_before_a_first_scan_is_a_noop(tmp_path):
    assert make(transcript(tmp_path)).rebuild_for_window() is None


def test_published_snapshots_are_immutable(tmp_path):
    watcher = make(transcript(tmp_path))
    watcher._tick_once()
    latest = watcher.get_latest()
    assert isinstance(latest.models, tuple)
    assert isinstance(latest.unpriced_models, tuple)


def test_snapshot_held_across_a_rescan_is_not_mutated(tmp_path):
    root = transcript(tmp_path)
    watcher = make(root)
    watcher._tick_once()
    held = watcher.get_latest()

    transcript(root, output_tokens=999)
    watcher._tick_once()

    assert held.total_tokens == 30
    assert watcher.get_latest().total_tokens == 1009


def test_a_pricing_failure_costs_the_readout_not_the_worker(tmp_path, monkeypatch):
    from tokitty import pricing

    def broken():
        raise pricing.PriceFileError("packaged prices.json: bad")

    monkeypatch.setattr(pricing, "table", broken)
    watcher = make(transcript(tmp_path))
    watcher._tick_once()
    assert watcher.get_latest().status == STATUS_UNAVAILABLE
    assert watcher.rebuild_for_window().status == STATUS_UNAVAILABLE


def test_thread_gets_the_given_name(tmp_path):
    import threading

    names = []
    done = threading.Event()

    def sleep_fn(seconds):
        names.append(threading.current_thread().name)
        done.set()
        return True

    watcher = make(transcript(tmp_path), sleep_fn=sleep_fn, name="usage-2")
    watcher.start()
    try:
        assert done.wait(timeout=2)
    finally:
        watcher.stop()
    assert names[0] == "usage-2"


# ---- yarn ---------------------------------------------------------------

def yarn_watcher(tmp_path, enabled, **kwargs):
    root = transcript(tmp_path / "projects")
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    flag = {"on": enabled}
    watcher = make(root, state_dir=state, yarn_slug="acct", yarn_enabled=lambda: flag["on"], **kwargs)
    return watcher, state, flag


def test_yarn_off_creates_nothing_and_changes_no_breakdown(tmp_path):
    watcher, state, _ = yarn_watcher(tmp_path, False)
    watcher._tick_once()
    plain = make(tmp_path / "projects")
    plain._tick_once()
    assert not (state / "yarn").exists()
    assert watcher.get_yarn_view() is None
    assert watcher.get_latest() == plain.get_latest()


def test_yarn_on_publishes_a_view_and_writes_the_account_file(tmp_path):
    watcher, state, _ = yarn_watcher(tmp_path, True)
    watcher._tick_once()
    assert isinstance(watcher.get_yarn_view(), yarn.AccountView)
    assert list((state / "yarn").iterdir())
    assert yarn.load_account(state, "acct").pending


def test_an_idle_scan_does_not_rewrite_the_account_file(tmp_path, monkeypatch):
    watcher, _, _ = yarn_watcher(tmp_path, True)
    saves = []
    real_save = yarn.save_account
    monkeypatch.setattr(yarn, "save_account", lambda *a: (saves.append(a), real_save(*a)))
    watcher._tick_once()
    watcher._tick_once()
    assert len(saves) == 1
    assert watcher.get_yarn_view() is not None


def test_rebuild_for_window_keeps_the_yarn_view(tmp_path):
    watcher, _, _ = yarn_watcher(tmp_path, True)
    watcher._tick_once()
    view = watcher.get_yarn_view()
    watcher.rebuild_for_window()
    assert watcher.get_yarn_view() is view


def test_a_yarn_failure_still_publishes_the_usage_snapshot(tmp_path, monkeypatch, capsys):
    watcher, _, _ = yarn_watcher(tmp_path, True)
    monkeypatch.setattr(yarn, "settle", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    watcher._tick_once()
    assert watcher.get_latest().status == STATUS_OK
    assert watcher.get_yarn_view() is None
    assert "tokitty: yarn: boom" in capsys.readouterr().err


def test_disabling_clears_the_view_and_reenabling_reloads(tmp_path):
    watcher, state, flag = yarn_watcher(tmp_path, True)
    watcher._tick_once()
    flag["on"] = False
    watcher._tick_once()
    assert watcher.get_yarn_view() is None
    assert watcher._yarn_ledger is None
    flag["on"] = True
    watcher._tick_once()
    assert watcher.get_yarn_view() is not None


def test_a_pass_that_does_not_scan_keeps_the_view(tmp_path):
    watcher, _, _ = yarn_watcher(tmp_path, True)
    watcher._tick_once()
    view = watcher.get_yarn_view()
    watcher._scanner.scan = lambda: (_ for _ in ()).throw(OSError("gone"))
    watcher._tick_once()
    assert watcher.get_latest().status == STATUS_UNAVAILABLE
    assert watcher.get_yarn_view() is view
