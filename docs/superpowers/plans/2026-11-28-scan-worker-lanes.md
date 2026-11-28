# Scan worker: instant wake-up and lanes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The scan-matching worker starts on a scan the moment it is saved and processes several scans at once, with the same results as one at a time in arrival order.

**Architecture:** Every `raw_scans` writer sends a Postgres NOTIFY on its own transaction; the worker keeps one LISTEN connection that sets an `asyncio.Event`, with the 2-second poll kept as a safety net. `run_once` becomes claim → plan → run: it matches each claimed scan read-only to learn what it touches, groups scans that share an asset, container or person, and runs the groups concurrently while each scan still goes through the unchanged `process_raw_scan`.

**Tech Stack:** Python 3.13, asyncio, SQLAlchemy async + asyncpg, PostgreSQL 16, pytest + pytest-asyncio (`asyncio_mode = "auto"`).

**Spec:** `docs/superpowers/specs/2026-11-28-scan-worker-lanes-design.md`

## Global Constraints

- Work only in the worktree `/Users/jrh1812/Developer/BaseCampV3/.claude/worktrees/scan-worker-lanes` on branch `scan-worker-lanes`. Never edit, run or stop anything in the main checkout; never stop or restart the dev stack's running workers.
- Run tests from `api/` with exactly this prefix, in the FOREGROUND, with a long timeout (600000 ms), never in the background:
  `PYTHONPATH=src SS_TEST_DB=serversherpa_test_scanlanes .venv/bin/python -m pytest <files> -q -p no:cacheprovider`
  (`PYTHONPATH=src` is required: the shared venv otherwise imports the main checkout's source.) Never run the whole suite (over 2 hours); run the files a task names.
- No migration, no database trigger or function, no schema change, no compose or Sirdar change.
- The body of `process_raw_scan` in `api/src/serversherpa/scans/worker.py` does not change.
- `run_once(maker)` keeps exactly one parameter and returns `bool`; `run_forever` calls it as `run_once(maker)` through the module global (tests replace `worker.run_once`).
- `BATCH_LIMIT` stays `50` and stays the retry sweep's limit; `RETRY_SWEEP_SECONDS` stays `900`.
- Channel name: `ss_raw_scans`. Payload: empty string.
- American English in code, comments and docs. Ruff line length 100.
- Commit after each task on `scan-worker-lanes`; end each commit message with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`. Never push or merge.

## Review Focus

1. Cancelling the worker in the middle of a batch must leave no transaction open; a leaked lane makes the next test's `TRUNCATE` hang forever. (Task 3 test `test_cancel_mid_batch_leaves_nothing_open`.)
2. A signal that lands between the end of a pass and the start of the wait must not be lost, and a scan committed before LISTEN is registered must not wait for the poll. (Task 2 tests `test_signal_between_pass_and_wait_is_kept`, `test_scan_saved_before_listen_is_not_left_waiting`.)
3. A scan value the matcher raises on (a 25-digit number, non-RFID) must not stop the batch or the worker. (Task 3 test `test_a_value_the_matcher_raises_on_does_not_stop_the_batch`.)
4. A listen connection that fails to open, or dies, must leave the worker processing by polling and reconnecting, without a reconnect storm. (Task 2 tests `test_no_listener_still_processes_by_polling`, `test_a_dropped_listener_is_replaced`.)
5. Two scans of one asset reaching it by different identifiers (serial number, RFID tag), and scans of two assets in one container, must run in raw id order and never overlap. (Task 3 tests `test_same_asset_by_serial_and_tag_keeps_arrival_order`, `test_assets_in_one_container_never_overlap`.)

---

### Task 1: Scan writers signal the worker

**Files:**
- Create: `api/src/serversherpa/scans/wake.py`
- Modify: `api/src/serversherpa/api/routes/kiosk.py` (`_store_scan_batch`, `enroll_rfid`, `pack_container_asset`, `load_truck_container`: the four functions that run `pg_insert(RawScan)`)
- Test: `api/tests/test_scan_wake_signal.py`

**Interfaces:**
- Produces: `serversherpa.scans.wake.CHANNEL = "ss_raw_scans"`; `async def signal_raw_scans(db: AsyncSession) -> None` (runs `SELECT pg_notify(:ch, '')` on `db`, never commits; modeled on `notifications.live.signal_inbox`).

- [ ] **Step 1: Write the failing tests** in `api/tests/test_scan_wake_signal.py`

A helper opens `conn = await notifications.live.connect_raw("-test")`, `await conn.add_listener("ss_raw_scans", cb)` where `cb` sets an `asyncio.Event`, and closes the connection in `finally`.

```python
async def test_signal_is_delivered_on_commit_only(db):
    # signal_raw_scans(db) then rollback -> no notification within 0.5 s
    # signal_raw_scans(db) then commit   -> notification within 2 s, payload ""

async def test_scan_batch_route_signals(client, db, seeded_user): ...
async def test_station_scan_route_signals(...): ...
async def test_rfid_enroll_route_signals(...): ...
async def test_container_pack_route_signals(...): ...
async def test_truck_load_route_signals(...): ...
# each: make the request the way that route's own test file does
# (test_kiosk_scans_api.py, test_kiosk_station_scans.py, test_kiosk_rfid_enroll_api.py,
# test_kiosk_containers_api.py, test_kiosk_trucks_api.py), assert it succeeded and wrote
# a raw_scans row, then assert the notification arrived within 2 s.

def test_every_raw_scan_writer_signals():
    # Guard. Parse every .py under src/serversherpa with ast. For each function (sync or
    # async) whose body contains a call pg_insert(RawScan) / insert(RawScan) or constructs
    # RawScan(...), assert the same function body also calls signal_raw_scans.
    # Must find at least 4 writers (so the scan itself cannot rot to "found none").
    # Also prove the guard bites: run the same check on a small source string with a
    # writer that does not signal and assert it is reported.
```

- [ ] **Step 2: Run** `tests/test_scan_wake_signal.py`. Expected: FAIL (`serversherpa.scans.wake` does not exist).

- [ ] **Step 3: Implement** `scans/wake.py` (`CHANNEL`, `signal_raw_scans`) and call `await signal_raw_scans(db)` once per request in each of the four writers, after the insert and before that request's commit. In `_store_scan_batch` call it only when `rows` is non-empty.

- [ ] **Step 4: Run** `tests/test_scan_wake_signal.py tests/test_kiosk_scans_api.py tests/test_kiosk_station_scans.py tests/test_kiosk_rfid_enroll_api.py tests/test_kiosk_containers_api.py tests/test_kiosk_trucks_api.py`. Expected: all PASS.

- [ ] **Step 5: Commit** `feat(scans): scan writers signal the matching worker`

---

### Task 2: The worker wakes on the signal

**Files:**
- Modify: `api/src/serversherpa/scans/wake.py`
- Modify: `api/src/serversherpa/scans/worker.py` (`run_forever` only)
- Test: `api/tests/test_scan_wake_listener.py`

**Interfaces:**
- Consumes: `CHANNEL`, `signal_raw_scans` (Task 1); `notifications.live.connect_raw(suffix)`.
- Produces, in `scans/wake.py`:

```python
RECONNECT_SECONDS = 30.0   # least time between two attempts to open the listen connection
HEALTH_SECONDS = 15.0      # an idle listen connection is checked this often
HEALTH_TIMEOUT = 10.0

class WakeListener:
    connected: bool                      # property: a live LISTEN connection is held
    def clear(self) -> None              # forget a pending signal (call BEFORE a pass)
    async def wait(self, timeout: float) -> bool   # True if signaled, False on timeout
    async def ensure(self) -> bool       # see below; returns `connected`; NEVER raises
    async def close(self) -> None        # close the connection; safe to call twice
```

`ensure()`: when not connected and the last attempt was at least `RECONNECT_SECONDS` ago (or there was none), connect with `connect_raw("-wake")` and `add_listener(CHANNEL, ...)`; on success **set the event** (a scan saved before LISTEN got no signal) and register a termination listener that marks the connection lost. When connected and the last check was at least `HEALTH_SECONDS` ago, run `SELECT 1` under `HEALTH_TIMEOUT`; on failure drop the connection. Log one WARNING when the connection is lost or cannot be opened, and one INFO when it comes back; no log line per failed retry beyond the first. Use `time.monotonic()` read through the module (`wake.time.monotonic`) so tests can move the clock.

- `run_forever(poll_seconds)` loop becomes: paused handling unchanged (sleeps `poll_seconds`, ignores signals); otherwise `wake.clear()` → `worked = await run_once(maker)` → if not worked: `await wake.ensure()` then `await wake.wait(poll_seconds)`. Call `ensure()` once before the loop too. The start-up log line adds whether the wake-up connection is up. `await wake.close()` in the existing `finally`.

- [ ] **Step 1: Write the failing tests** in `api/tests/test_scan_wake_listener.py` (reuse `_raw` and the `_fresh` fixture idea from `tests/test_scan_worker.py`)

```python
async def test_idle_worker_processes_a_new_scan_within_a_second(db):
    # run_forever(poll_seconds=30); wait until the SystemProcess heartbeat row exists and
    # one idle pass has happened; insert an Asset + RawScan and signal_raw_scans(db),
    # commit; assert the raw row is gone (processed) within 1.0 s.

async def test_signal_between_pass_and_wait_is_kept():
    # WakeListener unit: clear(); simulate a signal (the listener callback); then
    # wait(5) returns True at once (< 0.2 s). And: a signal, then clear(), then
    # wait(0.1) returns False.

async def test_scan_saved_before_listen_is_not_left_waiting(db):
    # A fresh WakeListener: ensure() returns True and wait(5) returns True at once
    # (the event is set by a successful LISTEN).

async def test_no_listener_still_processes_by_polling(db, monkeypatch):
    # monkeypatch notifications.live.connect_raw (as wake.py reaches it) to raise
    # OSError; run_forever(poll_seconds=0.05); a committed RawScan for an Asset is
    # processed; exactly one WARNING about the wake-up connection in caplog.

async def test_a_dropped_listener_is_replaced(db, monkeypatch):
    # ensure() -> connected; terminate the underlying connection; ensure() before
    # RECONNECT_SECONDS has passed -> not connected, no new connect attempt;
    # move wake.time.monotonic forward 31 s; ensure() -> connected again, event set.

async def test_health_check_notices_a_dead_connection(db, monkeypatch):
    # connected; make the connection's execute raise; move the clock 16 s;
    # ensure() -> connection dropped (connected False).

async def test_close_is_safe_twice_and_releases_the_connection(db):
    # after close(): connected False; pg_stat_activity has no row whose
    # application_name ends with "-wake"; close() again does not raise.

async def test_paused_worker_ignores_signals(db, monkeypatch):
    # poll_workers_paused -> True: a signal does not make run_once run.
```

- [ ] **Step 2: Run** `tests/test_scan_wake_listener.py`. Expected: FAIL (`WakeListener` not defined).

- [ ] **Step 3: Implement** `WakeListener` and the `run_forever` change.

- [ ] **Step 4: Run** `tests/test_scan_wake_listener.py tests/test_scan_wake_signal.py tests/test_scan_worker.py tests/test_cli_scan_matching_worker.py tests/test_system_admin_api.py tests/test_system_wiring.py`. Expected: all PASS, and the run ends (no hang).

- [ ] **Step 5: Commit** `feat(scans): the matching worker wakes when a scan is saved`

---

### Task 3: Lanes

**Files:**
- Modify: `api/src/serversherpa/config.py` (one setting, in the Database block's neighborhood or a new "Scan worker" block)
- Modify: `api/src/serversherpa/scans/worker.py` (`run_once`, new helpers, `run_forever` log lines; NOT `process_raw_scan`, NOT `_stamp_error`)
- Test: `api/tests/test_scan_worker_lanes.py`

**Interfaces:**
- Consumes: `match_scan(db, scanned_value, *, scan_type, trace=None)` and `Match(match_type, target_id, matched_on)` from `scans/matching.py`; `ContainerAsset(asset_id, container_id)`; `process_raw_scan(maker, raw_id) -> str`.
- Produces:
  - `Settings.scan_worker_lanes: int = 8` (env `SS_SCAN_WORKER_LANES`).
  - `worker.FRESH_LIMIT = 200` (first-attempt rows claimed per pass).
  - `worker.lane_count() -> int` = `max(1, min(settings.scan_worker_lanes, settings.database_pool_size))`, read from `get_settings()` on each call.
  - `async def plan_groups(maker, ids: list[int], lanes: int) -> list[list[int]]`: every id appears in exactly one group; each group is sorted ascending; groups are returned ordered by their lowest id.
  - `run_once(maker) -> bool` (signature unchanged).

Behavior, from the spec's "Lanes" section:
- **Claim:** the two existing queries; the first uses `FRESH_LIMIT`, the sweep keeps `BATCH_LIMIT`. Drop duplicate ids, keep order.
- **Plan:** up to `lanes` scans at a time, each in its own short session: read `scanned_value`, `scan_type` for the id (a missing row touches nothing), run `match_scan` with no trace. Any exception from one scan's planning is caught and logged at DEBUG; that scan touches nothing. Then one query: `select(ContainerAsset.asset_id, ContainerAsset.container_id).where(ContainerAsset.asset_id.in_(matched asset ids))`. What a scan touches: asset match → `("asset", id)` plus `("container", cid)` when contained; container match → `("container", id)`; person match → `("person", id)`; no match → nothing.
- **Group:** scans sharing any thing are one group, transitively (union-find or equivalent). A scan touching nothing is its own group.
- **Run:** groups concurrently, at most `lanes` in flight (a semaphore); within a group, `await process_raw_scan(maker, raw_id)` in ascending id order. Call it through the module global (`process_raw_scan` looked up at call time) so tests can wrap it. All groups are awaited together (`asyncio.TaskGroup` or `gather`); on cancellation every lane task is cancelled **and awaited** before `run_once` re-raises. `process_raw_scan` already swallows per-scan errors; an unexpected exception escaping a lane is logged and must not stop the other lanes.
- **Log:** `run_forever` keeps a count of scans handled; at most once every 30 seconds, and only if the count is above zero, one INFO line with the count, scans per second over that window, and the lane count; then reset. The start-up line names the lane count.

- [ ] **Step 1: Write the failing tests** in `api/tests/test_scan_worker_lanes.py`

Shared helpers: `_raw(value, status=..., scan_type=...)` as in `tests/test_scan_worker.py`; a fixture that resets `worker._last_sweep` and the rule cache; a `spy` that wraps `worker.process_raw_scan` to record `(raw_id, start, end)` (with a small `asyncio.sleep(0.05)` inside the wrapper before delegating, so overlap is observable) and a helper `overlap(a, b)`; `monkeypatch.setenv("SS_SCAN_WORKER_LANES", ...)` + `get_settings.cache_clear()` to set lanes.

```python
async def test_same_asset_by_serial_and_tag_keeps_arrival_order(db):
    # Asset(serial_number="SN-1", rfid_tag="E2801", status="unknown").
    # Rules: trigger "rfid_1_cage_exit"/asset -> set_asset_status "rfid_1_cage_exit";
    #        trigger "rfid_4_into_cage"/asset -> set_asset_status "rfid_4_into_cage".
    # RawScan 1: value "E2801", scan_type "rfid",    status "rfid_1_cage_exit"
    # RawScan 2: value "SN-1",  scan_type "barcode", status "rfid_4_into_cage"
    # plus 30 scans of 30 other assets in the same batch; lanes = 8; run_once.
    # Assert asset.status == "rfid_4_into_cage", and in the spy scan 1 ended before
    # scan 2 started. Repeat the whole scenario 10 times in the test.

async def test_assets_in_one_container_never_overlap(db):
    # Container C with assets A and B (ContainerAsset rows), asset D in no container,
    # asset E in container F. One scan each. lanes = 8.
    # Assert: not overlap(A, B); and at least one pair among (A or B, D, E) overlaps.

async def test_container_scan_shares_a_lane_with_its_assets(db):
    # scan of container C by name + scan of asset A inside C: never overlap, id order.

async def test_different_assets_run_at_the_same_time(db):
    # 16 assets, one scan each, lanes = 8: the spy's peak number in flight is > 1
    # and <= 8.

async def test_lanes_setting_is_capped(monkeypatch):
    # lanes 0 -> lane_count() == 1; lanes 500 -> == settings.database_pool_size;
    # default -> 8.

async def test_one_lane_runs_one_at_a_time(db):
    # lanes = 1, 10 assets: peak in flight == 1; all processed.

async def test_a_rule_failure_does_not_stop_the_scans_around_it(db):
    # Asset X with a rule whose action fails (set_asset_status "not-a-key", as in
    # test_scan_worker.test_rule_error_rolls_back_and_logs_error_execution) on the
    # FIRST of two scans of X (different statuses), plus scans of other assets.
    # Assert: first scan of X stays raw and is stamped; second scan of X is processed;
    # every other asset's scan is processed; run_once returned True.

async def test_a_value_the_matcher_raises_on_does_not_stop_the_batch(db):
    # RawScan value "1" * 25, scan_type "barcode" (int overflows assets.legacy_id),
    # plus 5 ordinary scans. run_once does not raise; the 5 are processed; the odd
    # one is still raw with match_attempted_at set and match_trace["outcome"] == "error".

async def test_one_lane_and_eight_lanes_give_the_same_result(db):
    # A mixed batch: 2 scans each for 3 assets (two of them in one container), a
    # container scan, a person scan (Person.rfid_tag, scan_type "rfid"), 2 unmatched.
    # Build it, run with lanes = 1, snapshot (asset statuses, processed rows as
    # (raw_scan_id, match_type, target id), raw rows left as (id, stamped?)).
    # Truncate/rebuild the same data, run with lanes = 8, same snapshot shape:
    # equal after mapping ids by scanned_value.

async def test_plan_groups_shape(db):
    # plan_groups returns every id exactly once, each group ascending, an unmatched
    # scan alone, and a chain (A in C, B in C, scan of C) as one group.

async def test_retry_sweep_goes_through_the_planner(db, monkeypatch):
    # a stamped (attempted long ago) raw scan whose asset now exists + a fresh scan of
    # the same asset: both processed in one run_once, the older id first.

async def test_fresh_limit_and_sweep_limit_are_separate(db, monkeypatch):
    # FRESH_LIMIT = 3, BATCH_LIMIT = 1: with 5 fresh + 2 old stamped rows, one
    # run_once handles 3 fresh and 1 stamped.

async def test_cancel_mid_batch_leaves_nothing_open(db):
    # 8 assets; wrap process_raw_scan to block on an Event after it is entered;
    # start run_once as a task, wait until lanes are inside, cancel the task and
    # await it. Then: every lane task is done; a `SELECT count(*) FROM pg_stat_activity
    # WHERE datname = current_database() AND state = 'idle in transaction'` on a fresh
    # connection is 0 once the engine is disposed; and a TRUNCATE of raw_scans under
    # `SET lock_timeout = '2s'` succeeds.

async def test_busy_worker_logs_its_rate(db, monkeypatch, caplog):
    # run_forever with scans to do and the 30 s window forced to 0: one INFO line
    # containing the scan count and "lanes"; none when there was nothing to do.
```

- [ ] **Step 2: Run** `tests/test_scan_worker_lanes.py`. Expected: FAIL (`plan_groups`, `lane_count`, `FRESH_LIMIT` not defined).

- [ ] **Step 3: Implement** the setting, `lane_count`, `plan_groups`, the new `run_once`, and the log lines.

- [ ] **Step 4: Run** `tests/test_scan_worker_lanes.py tests/test_scan_worker.py tests/test_scan_wake_listener.py tests/test_scan_wake_signal.py tests/test_cli_scan_matching_worker.py tests/test_system_admin_api.py tests/test_system_wiring.py tests/test_scan_matching.py tests/test_status_rules_off_move.py tests/test_rule_notice_sweep.py tests/test_kiosk_scans_api.py tests/test_kiosk_station_scans.py tests/test_kiosk_rfid_enroll_api.py tests/test_kiosk_containers_api.py tests/test_kiosk_trucks_api.py`. Expected: all PASS with no existing test file edited, and the run ends (no hang).

- [ ] **Step 5: Run** `.venv/bin/ruff check src/serversherpa/scans src/serversherpa/config.py tests/test_scan_worker_lanes.py tests/test_scan_wake_listener.py tests/test_scan_wake_signal.py`. Expected: no findings.

- [ ] **Step 6: Commit** `feat(scans): the matching worker runs scans in lanes`
