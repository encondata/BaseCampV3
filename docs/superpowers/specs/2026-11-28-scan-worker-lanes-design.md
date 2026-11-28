# Scan worker: instant wake-up and lanes — design

Date: 2026-11-28 · Status: approved by Jimmy 2026-11-28; built on branch
`scan-worker-lanes`. Section 6 (one active worker) was added by the final
review and is Claude's call, listed under "Decisions Claude made for Jimmy".

## Intent

Jimmy ran the move load test against rc1 and saw scans queue up. He does
not want the product to ever feel slow, and asked whether the answer is
more machines or more resources. It is neither: one worker matches scans
one at a time. This change makes that worker start on a scan the moment it
arrives and work on several scans at once, with the same results as today.

## What the runs showed (rc1, Fast speed)

| Run | Scans sent | Peak waiting | Typical wait | Slowest 5% |
|---|---|---|---|---|
| 500 servers | about 13 a second | 433 | 1.7 s | 12.8 s |
| 10,000 servers | about 32 a second | 12,368 | 4.8 min | 7.4 min |

- The worker's ceiling on rc1 is about 26 scans a second (the queue
  drained at 25.7 a second once sending stopped): about 38 ms a scan.
- The database had headroom throughout: about 1 ms to answer, 45 to 56 of
  200 connections, nothing waiting on a lock. The scan worker never had
  more than one query running.
- Storing a scan (the API call) took about 128 ms in both runs. Taking
  scans in is not the problem.
- With an empty queue a scan still waited up to 2 seconds, because the
  idle worker sleeps 2 seconds between checks.

A local timing test (database on the same machine, 400 scans, two rules
with three actions) measured the worker's own CPU at about 2 ms a scan. So
on rc1 most of the 38 ms is the worker waiting for database answers, about
10 to 15 round trips a scan, one after another. With 8 scans in flight the
same local test ran 2.7 times faster (182 → 491 scans a second), at which
point the worker's one CPU core was the limit.

## How it works today

- `api/src/serversherpa/scans/worker.py`. `run_forever` loops: `run_once`
  reads up to 50 waiting ids (`match_attempted_at IS NULL`, lowest id
  first), adds up to 50 retry ids every 900 seconds, then calls
  `process_raw_scan` for each id, one after another. When a pass finds
  nothing it sleeps `poll_seconds` (2.0).
- `process_raw_scan` is one transaction per scan: lock the raw row
  (`FOR UPDATE SKIP LOCKED`), match, insert the processed row, run the
  status rules, delete the raw row, commit. A failure rolls the scan back
  and a second transaction stamps the attempt and logs an error execution.
- Status rules (`status_rules/engine.py`, `catalog.py`) read the current
  status of the asset, its move row and its container in their conditions,
  and set those same fields. An asset scan can read and set the status of
  the container the asset is in.
- Four places write `raw_scans`, all in `api/routes/kiosk.py` (scan
  batches, RFID enroll, container pack/unpack, truck load/unload). None
  signals the worker.
- One `scan-matching-worker` container per slot
  (`deploy/stack/api/compose.yml`). An environment with two slots
  (production always; rc1 is one) runs two of them against the same
  database, the live slot's and the idle slot's. Today they race: each
  skips a scan the other holds and goes on to the next, so two scans of
  one server can be applied out of order whenever both are in the same
  batch. "10/10 workers" on the status page counts ten different
  services, not ten scan workers.
- `notifications/live.py` already keeps a LISTEN connection for the inbox
  (`connect_raw`), so LISTEN/NOTIFY works against rc1's managed database.

## Goals

1. A scan that arrives while the worker is idle starts being processed at
   once, not up to 2 seconds later.
2. The worker processes several scans at the same time.
3. The results are the same as processing one at a time in arrival order:
   same processed rows, same statuses, same rule executions, same
   notifications, same error handling.
4. The 10,000-server Fast run on rc1 keeps waiting scans near zero with a
   typical wait under 1 second. Rerunning the load test is the proof.

## Not in this change

- Running the API as more than one process. It is one process on one core
  today, and the kiosk sync call slowed from 1 s to 6.3 s in the big run.
  That is its own change.
- A bigger machine, or moving services to other machines.
- More than one copy of the scan worker.
- Making a single scan cheaper (grouped commits, fewer round trips).
- Any page or status-page change.

## What would make this a failure

- A server ending on the wrong status because two of its scans were
  applied out of order.
- A scan lost, processed twice, or stuck because the wake-up signal was
  missed or its connection dropped.
- One bad scan stopping the scans around it.

## Approaches

**A. One worker, several lanes (picked by Jimmy).** The worker takes a
batch, works out which asset or container each scan belongs to, and runs
them side by side; scans for the same asset or container share a lane and
keep their order. One process, no deploy change, each scan keeps its own
transaction.

**B. Several copies of the worker.** Uses more CPU cores, but no copy
knows what the others hold, so two scans of one server can be applied out
of order when there is a backlog. Preventing that needs a coordinator,
which is A with more parts. The worker's own CPU cost (about 2 ms a scan)
means one copy is not the limit.

**C. One lane, cheaper scans.** Commit in groups of 50. Two to three times
at best; one bad scan affects its group, and rule notifications change
from one per scan to one per group. Could be added on top of A later.

Instant wake-up is part of the change whichever is picked.

## Design

### 1. Wake-up

- **Signal.** One helper, `signal_raw_scans(db)`, runs
  `SELECT pg_notify('ss_raw_scans', '')` on the writer's own session, the
  way `signal_inbox` does for the inbox. Postgres delivers it when that
  transaction commits, so the rows are visible by the time the worker
  looks. Each of the four `raw_scans` writers in `api/routes/kiosk.py`
  calls it once per request, after its insert.
- **No migration and no database trigger.** A trigger needs a database
  function, and Sirdar's Seed Data build refuses any schema that has a
  function of its own (`_check_schema` in
  `sirdar/api/src/sirdar_api/seed/build.py`, a deliberate security guard).
  That guard stays as it is.
- **A guard test** so a writer cannot forget: it reads the API source and
  fails when a function that inserts into `raw_scans` does not also call
  `signal_raw_scans`. A forgotten signal would cost that writer's scans
  the old wait of up to 2 seconds, never a lost scan.
- **Listener** in the worker: one extra connection from
  `notifications.live.connect_raw("-wake")` that listens on
  `ss_raw_scans` and sets an `asyncio.Event`. The payload is ignored.
  The event is also set after every successful LISTEN (start-up and each
  reconnect), because a scan committed just before it gets no signal.
- **Loop**: clear the event, run a pass; if the pass found nothing, wait
  for the event or `poll_seconds`, whichever comes first. A signal that
  lands between the pass and the wait is not lost, because the event is
  cleared before the pass, not after.
- **The 2-second check stays** as the safety net. If the listen connection
  cannot be opened or drops, the worker logs one warning, keeps working by
  polling, and tries to reconnect on a later idle pass (no faster than
  every 30 seconds). While idle it also checks the connection with a
  `SELECT 1` every 15 seconds, as the inbox listener does, so a connection
  that died without saying so is noticed and replaced.
- The listener is closed when the worker stops (`finally`).
- The paused state (read-only maintenance mode) is unchanged: it sleeps
  `poll_seconds` and ignores signals.

### 2. Lanes

`run_once` becomes claim → plan → run.

- **Claim.** The same two queries as today. The first-attempt limit goes
  from 50 to 200 under a new constant; `BATCH_LIMIT` stays 50 and stays
  the retry sweep's limit (a test sets it), and the sweep keeps its 900
  seconds.
- **Plan.** For every claimed id, read `scanned_value` and `scan_type` and
  run the existing `match_scan` (read only, no trace kept), up to `lanes`
  at a time. Then one query on `container_assets` for the containers of
  the matched assets. If matching a scan raises here (a value the matcher
  cannot handle, such as a 20-digit number), the plan treats that scan as
  touching nothing and carries on; `process_raw_scan` then fails on it the
  way it does today and stamps it for the slow retry. Nothing in the plan
  step may stop the batch. Each scan gets the things it touches:
  - asset match: the asset, plus its container when it is in one;
  - container match: the container;
  - person match: the person;
  - no match or ambiguous: nothing.
- **Group.** Scans that share any thing go in the same group, and sharing
  chains (asset A in container C, asset B in container C: one group). A
  scan that touches nothing is a group of its own. Inside a group the
  scans are in raw id order, lowest first.
- **Run.** Groups run at the same time, at most `lanes` at once. Inside a
  group, scans run one after another through `process_raw_scan`, which
  does not change: it still locks the row, matches again inside its own
  transaction (that match is the one that counts and the one traced), and
  commits per scan. An exception from one scan is handled inside
  `process_raw_scan` as today and never stops its group or the batch.
- **Next batch** is claimed only when every group of this batch has
  finished. That is what keeps an asset's scans in order across batches.
- **Stopping.** The lanes of a batch are awaited together (a task group or
  `gather`, never loose tasks). When the worker is cancelled, every lane
  is cancelled and awaited before `run_once` returns, so no lane is left
  holding a transaction open.
- `run_once(maker)` keeps its one argument and still returns whether it
  found work; the lane count comes from the settings. `run_forever` keeps
  calling it through the module, because tests replace it there.

### 3. The setting

- `scan_worker_lanes: int = 8` in `config.py` (`SS_SCAN_WORKER_LANES`).
  The worker uses `max(1, min(setting, database_pool_size))`, so lanes can
  never ask for more connections than the pool keeps open. With 1 the
  worker runs one scan at a time. One difference from today even then: a
  retried old scan now runs before a newer scan of the same asset in the
  same batch (lowest id first), where today the fresh ones go first.
- No compose, Sirdar or database schema change: the default applies
  everywhere.
- The CLI's `--once` and `--poll-seconds` keep working as they do.

### 4. What the worker says

Once every 30 seconds while it is working, one INFO line: scans handled
since the last line, scans a second, and the lane count. Nothing when
idle. The start-up line names the lane count and whether the wake-up
connection is up.

### 5. Connections

The scan worker goes from 1 busy connection to at most `lanes`, plus the
listener. On rc1 that is about 10 more against 45 to 56 used of 200.

### 6. One active worker

Lanes keep an asset's scans in order inside one worker. Two workers on one
database (two slots) break that, and instant wake-up makes it worse: both
wake on the same signal and claim the same scans at the same moment. So
only one scan worker works at a time.

- A scan worker holds a Postgres session advisory lock
  (`pg_try_advisory_lock`, key `0x5353_5343_414E_574B`, "SSSCANWK") on a
  connection of its own from `notifications.live.connect_raw("-lock")`,
  not from the pool. Advisory locks are per database, so test databases
  and environments never meet.
- **Active** (it holds the lock): it runs as described above. Before each
  pass it checks the lock connection with a `SELECT 1` (10-second
  timeout). If the connection is gone the lock is gone with it, so the
  worker stops claiming and goes to standby.
- **Standby** (another worker holds it): it claims nothing. It keeps its
  lock connection open, tries for the lock on it every `poll_seconds`,
  and ignores wake-up signals. When the active worker stops or loses its
  connection, Postgres frees the lock and a standby takes over within one
  poll.
- **Lock connection cannot be opened:** the worker cannot know it is the
  only one, so it processes nothing. It logs one WARNING that says so
  (not one per poll), keeps trying every `poll_seconds`, and logs one
  INFO line when the connection opens again. Its log lines tell this
  state apart from the ordinary standby.
- The worker logs one INFO line each time it becomes active or goes to
  standby, and says which at start-up. Its heartbeat is unchanged, so the
  status page still counts it as running.
- The paused state keeps the lock.
- The lock connection is closed when the worker stops (`finally`), before
  the heartbeat is awaited.
- `--once` does not take the lock: it is a manual tool.
- A worker from an older release does not know the lock. Until both slots
  run a release that has it, the old worker keeps racing the new one, as
  it does today.

## Decisions Claude made for Jimmy

1. Wake-up is a signal sent by each scan route plus a guard test, not a
   database trigger. A trigger would have been harder to forget, but it
   needs a database function, which Sirdar's Seed Data build refuses on
   purpose; loosening that guard is not worth it for this.
2. Eight lanes by default.
3. Batch of 200 instead of 50 (only matters when there is a backlog).
4. The scan is matched twice: once to plan its lane, once for real inside
   its transaction. Planning costs a short session per scan (the raw row
   plus the matcher's lookups, usually one to three, at most nine) and
   leaves `process_raw_scan` untouched.
5. Arrival order means raw id order, as today, not the device's scan time.
6. A periodic log line instead of anything on a page.
7. Only one scan worker works at a time (section 6). Found by the final
   review: two-slot environments run two workers, which the first version
   of this design missed. Without it the "same results" goal does not hold
   on production. Cost: the idle slot's scan worker stands by instead of
   helping, which is what the lanes design needs anyway.
8. A scan whose planning fails is planned once more, alone, before it is
   treated as touching nothing, so a one-off database error does not put
   it in the wrong lane.

## Accepted limits

- If an asset's identifier or container changes between planning and
  running a scan (the time one batch takes: usually under a second, a few
  seconds under a backlog), that one scan may run outside its asset's lane. The scan is still processed correctly on its
  own. The same kind of race exists today between the API and the worker.
- Arrival order is the order the server numbered the scans. If two
  requests carrying scans of the same asset overlap, the later-numbered
  one can finish saving first and be applied first. Today the 2-second
  check usually hides this; with instant wake-up it can show. It needs two
  devices sending the same asset while the first request is still saving
  (tens of milliseconds).
- On a two-slot environment, the other slot's worker keeps racing until
  that slot also runs a release with the lock (section 6): one more Update.
- If the active worker loses its lock connection in the middle of a batch,
  a standby can start while that batch finishes (at most one batch).
- Manual status edits in the portal run the rules inside the API request
  and are not ordered against the worker. Unchanged.
- An errored or unmatched scan is retried later (900 seconds), so a later
  scan of the same asset can pass it. Unchanged.

## Tests the build must have

- Two scans of one asset in one batch, one by serial number and one by
  RFID tag, with rules where the order decides the final status: the later
  id wins, at 8 lanes, repeated enough to catch a race.
- Scans of two assets in the same container are never in flight together;
  scans of assets in different containers are.
- Scans of different assets overlap in time (several inside
  `process_raw_scan` at once).
- A scan whose rule fails does not stop the scan after it in the same
  group, or any other group.
- One lane and eight lanes produce the same rows and statuses for the same
  mixed batch (asset, container, person, unmatched).
- The retry sweep still picks up stamped rows, through the planner.
- Wake-up: with `poll_seconds` at 30, a scan inserted while the worker is
  idle is processed within a second.
- No listener (connect fails, or the connection is closed under it): scans
  are still processed by polling, and the worker reconnects.
- A scan committed before the listener is up is processed without waiting
  for the poll.
- Each of the four scan routes sends the signal, and the guard test fails
  for a `raw_scans` writer that does not.
- A scan whose value makes the matcher raise (a 25-digit number, not an
  RFID read) is stamped as an error and the rest of its batch is
  processed; the worker does not stop.
- Cancelling the worker in the middle of a batch leaves no transaction
  open (the next test's table clean-up does not hang).
- Two workers on one database: only the one holding the lock claims
  scans; when it stops, the other takes over within a poll; a worker
  whose lock connection is closed under it stops claiming.
- Two scans of one person stay in order.
- One lane and eight lanes also produce the same rule executions.
- A scan whose planning fails once and then works lands in its asset's
  lane.
- Existing worker, CLI, system admin and kiosk scan tests pass unchanged.

## Proof on rc1

After the change is deployed to rc1 (Jimmy's step, through Sirdar): a new
move from Generate, 10,000 servers, Fast. Compare peak waiting, typical
wait and slowest 5% with the first table. The same run also shows where
the next limit is; the worker's log line gives scans a second.

## Left to the builder

- File layout (a small `scans/wake.py` for the listener, or inside
  `worker.py`), function names, and how the planner's grouping is written.
- How the tests observe overlap and order.
- The exact wording of the log lines.
