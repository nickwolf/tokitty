"""Pure core of the opt-in "yarn" game: ledgers, scoring, achievements.

Two sides, each with exactly one writer. Each account's scan thread owns
an AccountLedger (what has been counted, from transcripts); the GUI thread
owns the GlobalState (yarn, achievements, limit tracking). Accounts publish
cumulative settled day totals and the GUI awards the difference against
what it has already applied, so re-applying a view never awards twice.
No Qt and no I/O beyond the load/save helpers.
"""

import copy
import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from tokitty.usage_scan import Occurrence, retention_start

YARN_DIRNAME = "yarn"
GLOBAL_FILENAME = "global.json"

# An occurrence is only counted once it has been quiet this long, so a
# message that is still being rewritten is not locked in half-written.
SETTLE_AGE = timedelta(minutes=30)
SETTLED_MARGIN = timedelta(days=1)

K = 1.0
MULTIPLIER_PER_ACHIEVEMENT = 0.05
FAMILIES = ("opus", "sonnet", "haiku", "fable")
NIGHT_END_HOUR = 4
NIGHT_OWL_DAYS = 5

BURN_LADDER = (
    ("burn_1m", 1_000_000),
    ("burn_10m", 10_000_000),
    ("burn_100m", 100_000_000),
    ("burn_1b", 1_000_000_000),
)
BURN_IDS = frozenset(a for a, _ in BURN_LADDER)
COLLECTOR_IDS = (("collector_2", 2), ("collector_3", 3), ("collector_4", 4))

PERFECT_MIN_PCT = 85.0
PERFECT_MAX_PCT = 99.0
RESET_JITTER = timedelta(hours=1)
CLEAN_STREAK_GOAL = 4
NINE_LIVES = 9

# (model, timestamp iso, input, output, cache_read, cache_write_5m, cache_write_1h)
Fingerprint = Tuple[Tuple[str, str, int, int, int, int, int], ...]


@dataclass(frozen=True)
class DayTotals:
    output: int = 0
    burn: int = 0
    night: bool = False


@dataclass
class AccountLedger:
    # key -> (occurrence timestamp iso, fingerprint seen at the previous scan)
    pending: Dict[str, Tuple[str, Fingerprint]] = field(default_factory=dict)
    # key -> occurrence timestamp iso, for keys already counted
    settled: Dict[str, str] = field(default_factory=dict)
    days: Dict[str, DayTotals] = field(default_factory=dict)
    families: Set[str] = field(default_factory=set)


@dataclass(frozen=True)
class AccountView:
    days: Dict[str, DayTotals]
    families: frozenset
    provisional: Dict[str, int]


@dataclass
class LimitTrack:
    resets_at: str = ""
    peak: float = 0.0
    capped: bool = False
    streak: int = 0


@dataclass
class GlobalState:
    enabled_at: str = ""
    yarn: float = 0.0
    applied: Dict[str, Dict[str, int]] = field(default_factory=dict)
    backfilled: Set[str] = field(default_factory=set)
    unlocked: Dict[str, str] = field(default_factory=dict)
    limits: Dict[str, LimitTrack] = field(default_factory=dict)
    recoveries: int = 0


def family_of(model: str) -> Optional[str]:
    """The Claude family named in a model id, else None (synthetic,
    advisor-unknown and unattributed records are not Claude models)."""
    lowered = (model or "").lower()
    for name in FAMILIES:
        if name in lowered:
            return name
    return None


def _fingerprint(occ: Occurrence) -> Fingerprint:
    return tuple(
        (
            r.model,
            r.timestamp.isoformat(),
            r.input_tokens,
            r.output_tokens,
            r.cache_read_tokens,
            r.cache_write_5m_tokens,
            r.cache_write_1h_tokens,
        )
        for r in occ.records
    )


def _local_date(ts: datetime, local_tz=None) -> str:
    return ts.astimezone(local_tz).date().isoformat()


def _one_per_message(occurrences) -> List[Occurrence]:
    """A resumed session copies messages into a second file, and the scanner
    presents both. Keep the copy with the most output: a shorter one was
    copied half-written."""
    best: Dict[str, Tuple[int, Occurrence]] = {}
    for occ in occurrences:
        output = sum(r.output_tokens for r in occ.records)
        if occ.key not in best or output > best[occ.key][0]:
            best[occ.key] = (output, occ)
    return [occ for _, occ in best.values()]


def settle(
    ledger: AccountLedger, occurrences, now: datetime, local_tz=None
) -> Tuple[AccountLedger, Dict[str, int]]:
    """Count occurrences that have been unchanged across two scans and are
    at least SETTLE_AGE old. Returns a new ledger plus the provisional
    output per local date for everything not yet settled."""
    days = dict(ledger.days)
    settled = dict(ledger.settled)
    families = set(ledger.families)
    pending: Dict[str, Tuple[str, Fingerprint]] = {}
    provisional: Dict[str, int] = {}

    for occ in _one_per_message(occurrences):
        if occ.key in settled:
            continue
        fp = _fingerprint(occ)
        prev = ledger.pending.get(occ.key)
        if prev is not None and prev[1] == fp and now - occ.timestamp >= SETTLE_AGE:
            for r in occ.records:
                day = _local_date(r.timestamp, local_tz)
                old = days.get(day, DayTotals())
                night = (
                    r.output_tokens > 0
                    and r.timestamp.astimezone(local_tz).hour < NIGHT_END_HOUR
                )
                days[day] = DayTotals(
                    output=old.output + r.output_tokens,
                    burn=old.burn
                    + r.input_tokens
                    + r.output_tokens
                    + r.cache_write_5m_tokens
                    + r.cache_write_1h_tokens,
                    night=old.night or night,
                )
                fam = family_of(r.model)
                if fam and r.output_tokens > 0:
                    families.add(fam)
            settled[occ.key] = occ.timestamp.isoformat()
            continue
        pending[occ.key] = (occ.timestamp.isoformat(), fp)
        for r in occ.records:
            if r.output_tokens:
                day = _local_date(r.timestamp, local_tz)
                provisional[day] = provisional.get(day, 0) + r.output_tokens

    # The scanner can no longer present these, so dedup no longer needs them.
    # The extra day covers a scanner whose prune ran at a slightly earlier
    # `now`: forgetting a key it still holds would count that message twice.
    cutoff = retention_start(now, local_tz) - SETTLED_MARGIN
    settled = {k: v for k, v in settled.items() if _parse_ts(v) >= cutoff}
    return AccountLedger(pending, settled, days, families), provisional


def view(ledger: AccountLedger, provisional: Dict[str, int]) -> AccountView:
    return AccountView(
        days=dict(ledger.days),
        families=frozenset(ledger.families),
        provisional=dict(provisional),
    )


def multiplier(state: GlobalState) -> float:
    n = sum(1 for a in state.unlocked if a not in BURN_IDS)
    return MULTIPLIER_PER_ACHIEVEMENT * n


def _award(before: float, extra: float, m: float) -> float:
    return K * (math.sqrt(before + extra) - math.sqrt(before)) * (1 + m)


def _prune_cutoff(now: datetime, local_tz=None) -> str:
    start = retention_start(now, local_tz).astimezone(local_tz).date()
    return (start - timedelta(days=1)).isoformat()


def apply(
    state: GlobalState, views: Dict[str, AccountView], now: datetime, local_tz=None
) -> Tuple[GlobalState, List[str]]:
    """Turn newly settled output into yarn, then unlock achievements.
    Idempotent: the award is the difference between the published day
    totals and what was applied before."""
    new = copy.deepcopy(state)
    m = multiplier(state)
    cutoff = _prune_cutoff(now, local_tz)

    # Per date: {slug: increment}. Dates behind the prune cutoff are never
    # awarded, or pruning applied rows would re-award them next time.
    increments: Dict[str, Dict[str, int]] = {}
    for slug, v in views.items():
        done = new.applied.get(slug, {})
        for d, totals in v.days.items():
            if d < cutoff:
                continue
            inc = totals.output - done.get(d, 0)
            if inc > 0:
                increments.setdefault(d, {})[slug] = inc

    fresh = {
        slug
        for slug, v in views.items()
        if slug not in new.backfilled and any(t.output > 0 for t in v.days.values())
    }
    for d in sorted(increments):
        before = sum(a.get(d, 0) for a in new.applied.values())
        backfill = sum(i for s, i in increments[d].items() if s in fresh)
        rest = sum(i for s, i in increments[d].items() if s not in fresh)
        new.yarn += _award(before, backfill, 0.0)
        new.yarn += _award(before + backfill, rest, m)
        for slug, inc in increments[d].items():
            new.applied.setdefault(slug, {})[d] = views[slug].days[d].output
    new.backfilled |= fresh

    for slug in list(new.applied):
        new.applied[slug] = {d: n for d, n in new.applied[slug].items() if d >= cutoff}

    return _unlock_scanner(new, views, now)


def _unlock_scanner(
    state: GlobalState, views: Dict[str, AccountView], now: datetime
) -> Tuple[GlobalState, List[str]]:
    families: Set[str] = set()
    night_days: Set[str] = set()
    burn = 0
    for v in views.values():
        families |= v.families
        for d, t in v.days.items():
            burn += t.burn
            if t.night:
                night_days.add(d)

    earned = []
    if state.yarn > 0:
        earned.append("first_yarn")
    earned += [a for a, n in COLLECTOR_IDS if len(families) >= n]
    if len(night_days) >= NIGHT_OWL_DAYS:
        earned.append("night_owl")
    earned += [a for a, n in BURN_LADDER if burn >= n]
    return _unlock(state, earned, now)


def _unlock(state: GlobalState, earned, now: datetime) -> Tuple[GlobalState, List[str]]:
    fresh = [a for a in earned if a not in state.unlocked]
    for a in fresh:
        state.unlocked[a] = now.isoformat()
    return state, fresh


def display_total(
    state: GlobalState, views: Dict[str, AccountView], now: datetime, local_tz=None
) -> int:
    """The number to show: banked yarn plus what provisional output would
    add at the current multiplier. Mutates and persists nothing."""
    applied, _ = apply(state, views, now, local_tz)
    total = applied.yarn
    m = multiplier(state)
    cutoff = _prune_cutoff(now, local_tz)
    prov: Dict[str, int] = {}
    for v in views.values():
        for d, n in v.provisional.items():
            if d >= cutoff:
                prov[d] = prov.get(d, 0) + n
    for d, n in prov.items():
        before = sum(a.get(d, 0) for a in applied.applied.values())
        total += _award(before, n, m)
    return int(math.floor(total))


def _as_aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def observe_limits(
    state: GlobalState,
    slug: str,
    weekly_pct: Optional[float],
    weekly_resets_at: Optional[datetime],
    session_capped: bool,
    weekly_capped: bool,
    recovered: bool,
    now: datetime,
) -> Tuple[GlobalState, List[str]]:
    """Fold one poll of one account into the limit achievements."""
    if weekly_pct is None or weekly_resets_at is None:
        return state, []
    new = copy.deepcopy(state)
    earned: List[str] = []
    capped = bool(session_capped or weekly_capped)
    resets = _as_aware(weekly_resets_at)

    track = new.limits.get(slug)
    if track is None or not track.resets_at:
        new.limits[slug] = LimitTrack(resets.isoformat(), float(weekly_pct), capped, 0)
    else:
        stored = _parse_ts(track.resets_at)
        if resets - stored > RESET_JITTER:
            clean = not track.capped
            if clean and PERFECT_MIN_PCT <= track.peak <= PERFECT_MAX_PCT:
                earned.append("perfect_week")
            track.streak = track.streak + 1 if clean else 0
            if track.streak >= CLEAN_STREAK_GOAL:
                earned.append("clean_streak_4")
            track.resets_at = resets.isoformat()
            track.peak = float(weekly_pct)
            track.capped = capped
        else:
            track.peak = max(track.peak, float(weekly_pct))
            track.capped = track.capped or capped
            if resets > stored:
                track.resets_at = resets.isoformat()

    if recovered:
        new.recoveries += 1
    if new.recoveries >= NINE_LIVES:
        earned.append("nine_lives")
    return _unlock(new, earned, now)


# ---- persistence -------------------------------------------------------

def _parse_ts(text: str) -> datetime:
    return _as_aware(datetime.fromisoformat(text))


def _slug_filename(slug: str) -> str:
    """A filename-safe stem that cannot leave the yarn dir or collide with
    global.json."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(slug)).replace("..", "_")
    safe = safe.lstrip(".") or "_"
    return "global_" if safe == "global" else safe


def _yarn_dir(state_dir) -> Path:
    return Path(state_dir) / YARN_DIRNAME


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def _read_json_dict(path: Path) -> dict:
    """The file's dict, or {} when there is none. A file that exists but can't
    be read raises: the caller saves what it loads, so an empty answer would
    overwrite a lifetime total. One that isn't a JSON object is kept as
    <name>.bad."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError:
        text = ""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        return data
    os.replace(path, path.with_suffix(path.suffix + ".bad"))
    return {}


def _int(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _num(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value) if math.isfinite(value) and value >= 0 else 0.0


def _str_map(value) -> Dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}


def _valid_ts_map(value: Dict[str, str]) -> Dict[str, str]:
    out = {}
    for k, v in value.items():
        try:
            _parse_ts(v)
        except ValueError:
            continue
        out[k] = v
    return out


def _str_set(value) -> Set[str]:
    if not isinstance(value, list):
        return set()
    return {v for v in value if isinstance(v, str)}


def _load_pending(value) -> Dict[str, Tuple[str, Fingerprint]]:
    out: Dict[str, Tuple[str, Fingerprint]] = {}
    if not isinstance(value, dict):
        return out
    for key, item in value.items():
        try:
            ts, recs = item
            fp = tuple(
                (str(m), str(t), *(_int(n) for n in nums)) for m, t, *nums in recs
            )
            if not isinstance(ts, str) or any(len(r) != 7 for r in fp):
                continue
            out[key] = (ts, fp)
        except (TypeError, ValueError):
            continue
    return out


def _load_days(value) -> Dict[str, DayTotals]:
    out: Dict[str, DayTotals] = {}
    if not isinstance(value, dict):
        return out
    for d, t in value.items():
        if isinstance(d, str) and isinstance(t, dict):
            out[d] = DayTotals(
                _int(t.get("output")), _int(t.get("burn")), t.get("night") is True
            )
    return out


def save_account(state_dir, slug: str, ledger: AccountLedger) -> None:
    data = {
        "pending": {k: [ts, [list(r) for r in fp]] for k, (ts, fp) in ledger.pending.items()},
        "settled": ledger.settled,
        "days": {
            d: {"output": t.output, "burn": t.burn, "night": t.night}
            for d, t in ledger.days.items()
        },
        "families": sorted(ledger.families),
    }
    _write_json(_yarn_dir(state_dir) / (_slug_filename(slug) + ".json"), data)


def load_account(state_dir, slug: str) -> AccountLedger:
    data = _read_json_dict(_yarn_dir(state_dir) / (_slug_filename(slug) + ".json"))
    return AccountLedger(
        pending=_load_pending(data.get("pending")),
        settled=_valid_ts_map(_str_map(data.get("settled"))),
        days=_load_days(data.get("days")),
        families=_str_set(data.get("families")),
    )


def save_global(state_dir, state: GlobalState) -> None:
    data = {
        "enabled_at": state.enabled_at,
        "yarn": state.yarn,
        "applied": state.applied,
        "backfilled": sorted(state.backfilled),
        "unlocked": state.unlocked,
        "limits": {
            s: {"resets_at": t.resets_at, "peak": t.peak, "capped": t.capped, "streak": t.streak}
            for s, t in state.limits.items()
        },
        "recoveries": state.recoveries,
    }
    _write_json(_yarn_dir(state_dir) / GLOBAL_FILENAME, data)


def load_global(state_dir) -> GlobalState:
    data = _read_json_dict(_yarn_dir(state_dir) / GLOBAL_FILENAME)
    applied: Dict[str, Dict[str, int]] = {}
    raw_applied = data.get("applied")
    if isinstance(raw_applied, dict):
        for slug, rows in raw_applied.items():
            if isinstance(slug, str) and isinstance(rows, dict):
                applied[slug] = {
                    d: _int(n) for d, n in rows.items() if isinstance(d, str)
                }
    limits: Dict[str, LimitTrack] = {}
    raw_limits = data.get("limits")
    if isinstance(raw_limits, dict):
        for slug, t in raw_limits.items():
            if isinstance(slug, str) and isinstance(t, dict):
                resets = t.get("resets_at")
                limits[slug] = LimitTrack(
                    resets_at=resets if isinstance(resets, str) else "",
                    peak=_num(t.get("peak")),
                    capped=t.get("capped") is True,
                    streak=_int(t.get("streak")),
                )
    enabled = data.get("enabled_at")
    return GlobalState(
        enabled_at=enabled if isinstance(enabled, str) else "",
        yarn=_num(data.get("yarn")),
        applied=applied,
        backfilled=_str_set(data.get("backfilled")),
        unlocked=_str_map(data.get("unlocked")),
        limits=limits,
        recoveries=_int(data.get("recoveries")),
    )
