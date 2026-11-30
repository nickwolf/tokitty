# Yarn: an opt-in incremental game over real usage

Issue: #318 (follow-ups #319, #320, #321). Status: built on this branch, 2026-11-30. Decisions so far (Nick, 2026-11-27): points reward using tokens well, not using more of them; a long-term "burn N tokens" ladder exists alongside that; the first release is a counter on the card plus unlock toasts, with no separate game window; the game is off by default and can be turned on in Settings and in the onboarding walkthrough; one yarn total across all accounts; Claude accounts only in the first release, Codex earns nothing yet. Installs that already finished the walkthrough get no prompt or hint; they find the switch in Settings.

The currency is called yarn. If the game grows a second currency later, yarn stays the base one.

## Where things stand

- Every account already has a `UsageWatcher` that rescans its transcripts on a daemon thread every 60 s (`usage_watcher.py:22`) and publishes an immutable snapshot that the GUI tick reads (`usage_watcher.py:80`). Claude and Codex both feed it, through `TranscriptScanner` and `CodexLedgerScanner` (`providers/claude.py:243`, `providers/codex.py:319`).
- The scanner's unit is an `Occurrence`: one appearance of one dedup key with its `BillingRecord`s, each record carrying model, timestamp, input, output, cache read, and 5m and 1h cache writes (`usage_scan.py:70-97`). Claude rewrites the same `message.id` several times in one transcript and the last occurrence is the complete one, so an occurrence can still change after it is first seen, and can shrink (see the per-model usage spec, 2026-09-08).
- The scanner forgets. `retention_start` keeps only what the widest display window needs, the calendar month or the trailing 7 days plus a margin (`usage_scan.py:179`). Claude Code also deletes old transcripts on its own schedule. Anything lifetime needs its own store.
- Codex count-only files (older CLIs, including the 0.147.0 that `codex exec` from WSL runs) produce records with `key=""` and a running total next to them (`providers/codex_ledger.py:196-215`). A ledger keyed on the dedup key alone would collapse all of them into one entry.
- Limit state (session and weekly percent, resets, capped) exists only for accounts the OAuth poller covers. API-key and no-subscription installs have tokens and no limits.
- Tray messages exist, but `TrayController.notify` returns False on macOS and when there is no tray icon (`qt/tray.py:181-192`). A toast-only design would show macOS users nothing.
- The walkthrough is Welcome, Accounts, Live activity, Done, built from one dict (`qt/walkthrough.py:546-551`). `Settings.onboarding_version` (`settings.py:66`) records that it was completed, so anyone who already finished it will never see a new walkthrough control unless that version is bumped.

## What the real numbers say

Measured 2026-11-27 with `TranscriptScanner` over one heavy Claude Code account:

| window | input | output | cache read | cache write 5m | cache write 1h |
|---|---|---|---|---|---|
| 24h | 697,011 | 258,942 | 51,384,000 | 9,968 | 1,295,288 |
| 7d | 1,395,872 | 728,150 | 144,170,554 | 18,619 | 3,020,089 |
| month | 5,617,039 | 3,581,425 | 856,313,065 | 297,566 | 17,096,005 |

Opus produced 3,519,180 of the month's 3,581,425 output tokens. Sonnet and Haiku together produced 1,078.

- Cache reads are 97% of all tokens (856.3M of 882.9M for the month). Any score or ladder over `total_tokens` is really a count of cache reads. The burn ladder below counts everything except cache reads; the score counts output only.
- The cache-hit ratio, cache read over everything that went in, was 96.2% for the day and 97.4% for the month. Claude Code manages caching itself, so this number barely moves and the user has little control over it. It was in the first pitch as a multiplier and is dropped: a multiplier that never changes rewards nothing.
- "Bonus for using other models" would pay out almost never on an account like this one. Model variety stays as a one-time collection achievement, not an ongoing multiplier.

## Rule zero: the cat stays a gauge

The game never changes mood, pose, or the ladder in `mood.py`. It does not borrow the done hop either, because that already means a session finished, and an unlock would make the cat report activity that did not happen. A dedicated unlock animation is under Deferred. With the setting off, nothing in this doc runs: no ledger file, no extra work in the scan thread, no UI.

## Scoring

### Yarn

Yarn comes from output tokens, through a square root over the local calendar day's output summed across all Claude accounts, awarded as that total grows. The square root is taken over the combined total, never per account: sqrt(a) + sqrt(b) is more than sqrt(a + b), so a per-account root would pay more for splitting the same work across two accounts.

```
award = k * (sqrt(day_output_after) - sqrt(day_output_before)) * (1 + multiplier_now)
```

Awards accumulate as floats and the counter shows the floor. With k = 1 and no multiplier, the measured day above (258,942 output) earns 508 yarn, a day at a quarter of that earns 254, and four times that earns 1,017. Heavy use still earns more, but doubling usage earns about 41% more instead of 100%, so burning tokens for yarn is a bad trade. Days are local because the user reads them that way (same reasoning as `window_start`). The calendar day replaces the 5-hour session window, which API-key accounts do not have.

### Multipliers

Each achievement in the main list adds 0.05 to `multiplier`, so ten unlocks make the factor `1 + multiplier` equal 1.5. Burn-ladder tiers add nothing: they reward volume, and the multiplier is meant to reward everything else. Because the award is taken per increment, an unlock at 5 PM boosts only output after 5 PM, never the morning's. Yarn from the backfill (below) uses a multiplier of zero, including for achievements that the same backfill unlocks.

### Achievements for the first release

This list is limited to what the data that exists today can compute, and each row names its source. Achievements are global, so one whose source no account can provide (the OAuth ones on an API-key-only setup) stays hidden instead of showing as locked forever.

| id | rule | source |
|---|---|---|
| `first_yarn` | first day with any yarn | scanner |
| `collector_2`, `collector_3`, `collector_4` | output from 2, 3, 4 distinct Claude model families (Opus, Sonnet, Haiku, Fable) | scanner |
| `perfect_week` | a weekly reset arrives with the week's peak between 85% and 99% and no session or weekly cap during it; a `resets_at` moving by an hour or less counts as the same week | OAuth limits |
| `clean_streak_4` | four weekly resets in a row with no cap | OAuth limits |
| `nine_lives` | recover from a capped limit nine times (consolation prize, still +5%) | OAuth limits, `detect_activate` |
| `night_owl` | output between 00:00 and 04:00 local on five different days | scanner |

### The burn ladder

Lifetime tokens excluding cache reads: input plus output plus both cache writes. Tiers at 1M, 10M, 100M, and 1B. At the measured month (26,592,035 such tokens), that is about one day to the first tier, under two weeks to the second, about four months to the third, and about three years to the last. A lighter user would take far longer to reach the top tiers, which is fine for a long-term goal.

### Deferred

Ideas from the pitch that need either a definition or a data source first: "right-sized model" (no computable definition of a simple turn yet), lean context per call (needs a calibration pass like the table above, over the per-call context size), an unlock animation for the cat (needs art), hook-based ones such as two hours with no permission prompt (need hooks installed and a decision on what a missing hook means), spending yarn, a weekly prestige loop, a second currency, and Codex accounts.

## The ledger

A new `tokitty/yarn.py` holds the pure logic. Every state file has exactly one writer, because there is one watcher thread per account plus the GUI thread, and an atomic replace stops torn files but not lost updates between writers that each read stale state:

- `<state_dir>/yarn/<account slug>.json` holds that account's settle tracking and day aggregates. Only that account's watcher reads or writes it.
- `<state_dir>/yarn/global.json` holds achievements, the multiplier, and the yarn total. Only the GUI thread writes it.

Both are written atomically (temp file, then replace), like `settings.json`.

- Key: `(provider, account slug, dedup key)`. Codex is out of the first release. When it joins, its count-only records need a synthetic key such as `count:<file path>:<running total>`, tested against real files first, since the running total is the only stable thing they carry.
- Settling: an occurrence counts toward the persisted day total only once it is at least 30 minutes old and unchanged since the previous scan. Until then its output is provisional. The counter shows settled yarn plus the same award formula taken over settled plus provisional output for the current day, recomputed every scan and never persisted. This handles a rewrite that shrinks an occurrence without ever having to take persisted yarn back.
- Compaction: settled entries collapse into per-day aggregates as they settle, and the per-key entries are dropped one day after they pass `retention_start`. The extra day covers a scanner whose prune ran at a slightly earlier `now`, which would otherwise present a key the ledger had already forgotten. The file then grows by one small row per day per account instead of one row per message.
- Restarts: tokens used while Tokitty was closed are picked up on the next scan as long as the transcripts are still inside retention, and settled keys are not counted twice.
- Backfill: turning the game on credits whatever the scanner already holds, so most users unlock something in the first minute. "Lifetime" means since the game was turned on plus that one backfill, and the Settings page says so. Nothing older is recovered.

## Where it runs

At the end of each `UsageWatcher` pass, on the scan thread, `yarn.settle` goes from (account ledger, occurrences, now) to (account ledger, provisional output per day), using the same `now` as the scan. The watcher persists its own account file and publishes a `yarn.AccountView` in its snapshot: cumulative settled output, burn and night flag per local day, the model families seen, and the provisional output. `app.tick` hands the views to `yarn.apply`, which awards the difference between each account's published day totals and the totals it has already applied, so applying the same view twice awards nothing and no sequence numbers are needed. Limit achievements go through `yarn.observe_limits` from `step_unit`, where the previous and current polls already meet. The GUI thread then persists the global file. No new timers, threads, or wake-ups.

## UI

- Counter: a 16 px pixel yarn ball and the total, at the start of the account-label row (`layout["account_label"]`, the row under the status line), with the label still right-aligned at the end of the row. It shows on the first card only, since the total covers all accounts. Nick picked this placement (option A) and the "wrapped" ball on 2026-11-28 from offscreen renders of the real widget with Segoe UI and a real account label: "184,302" and "claude-personal" fit on one row in both cat homes and in the models view, and the status line keeps its full width. When #271 moves the label to the side away from the cat, the counter takes the other end of the row on cat-right cards.
- The classic card design shows no counter for now. Its account label sits in a 100 px corner over the stats (`ACCOUNT_LABEL_RECT`), and the counter plus its gap would leave the label about 27 px. The game still runs there, and unlock notices still show.
- Ball sprite: 8 by 8 cells at 2 px, drawn in the same cell style as the cat. Colours are x `#7a2e44`, h `#f6b8c6`, a `#e07a92`, b `#c4506c`, and t (the loose end) `#c4506c`.

```
..xxxx..
.xhaabx.
xhabbabx
xabbabbx
xbbabbax
xbabbaax
.xbaabx.
..xxxxtt
```

- Unlocks: a tray message through `TrayController.notify`. When that returns False (macOS, no tray), the card's status line shows the unlock for 8 s instead. When one scan produces several unlocks, they become one message ("3 unlocked: ..."); a single one reads "Unlocked: Night owl", short enough for the status line.
- Settings: one switch on the General tab, "Yarn game", with a line saying it is local only and counts from when it was turned on. An achievements list in Settings is optional for the first release.
- Walkthrough: a checkbox on the Done page, unchecked, using the walkthrough's existing `_CheckBox`. No new step.

## Validation

- Unit tests for `yarn.py` with fixture occurrences: the square-root curve, the settle rule (a shrinking rewrite before and after 30 minutes), compaction, and a restart that must not double-count.
- A golden test that with the setting off, no file is written and the snapshot is unchanged.
- A recount of the table above from the real ledger after one week, checking that yarn matches the formula over the measured output.
