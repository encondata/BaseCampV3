# Scans update the move they name + Reprocess scans (developer tool)

Date: 2026-12-16. Status: approved by Jimmy 2026-12-16, with one addition: only scans from the
last 24 hours are reprocessed.

## Intent and the why

On the dev server, kiosk RFID scans for ten `test-server-*` assets ran their
status rules, but the move (`test`) was Planned, so every **Set move asset
status** action skipped with `no_active_initiative`. The assets' own status
changed; their status on the move stayed at `loaded_in_system`. Rules run once,
when the scan worker matches a scan, so nothing could put those scans through
the rules again.

Jimmy wants two things:

1. **Stop it happening.** Every one of those 70 scans already named its move:
   the kiosk sends the move it is set up for, and the worker stores it on
   `processed_scans.initiative_id`. The worker throws that away for an ordinary
   scan and guesses "the in-progress move holding this asset, nearest its
   start". Jimmy decided: **a scan updates the move it names, whatever that
   move's status.**
2. **A way to fix a move after the fact.** A developer-only **Reprocess scans**
   tool replays one move's device scans, oldest to newest, through the status
   rules as they stand today, so the move's statuses end where its scans say
   they should. It shows a dry run to review before anything changes.

## Goals

- A scan that names a move anchors its rules to that move's row for the asset,
  regardless of the move's status.
- A developer can pick a move, see exactly what a replay would change, and
  apply it.
- The replay is correct: scans in time order, nothing else processing scans
  for those assets while it runs, all-or-nothing.
- Every replayed execution is visible as a replay in the Executions log.

## Non-goals

- Re-matching scans. Each scan keeps the asset (or container, person) it
  already matched; only rules run again.
- Replaying across moves, or every scan in the system.
- Replaying scans that name no move (older apps, unset devices, scans saved
  before migration 0125 added `processed_scans.initiative_id`).
- A tool for non-developers.

## Anti-goals (a failure even if it technically works)

- Notifications or inbox notices sent for hours-old scans.
- A replay that interleaves with live scans and leaves an asset on the wrong
  status.
- A partial replay: some assets moved, the rest not, after a rule fails.
- Anything that changes data without the developer first seeing a dry run.

## Decisions (Jimmy's)

- Scans update the move they name, whatever its status.
- Reprocess replays **device scans only**. Portal status edits (hand edits) are
  not replayed, so an asset set by hand after its last scan goes back to what
  that scan said. The review flags those assets.
- **Developer only.** Lives on Developer tools (`/dev`), gated on the
  developer-only `devtools` permission, like Matching rules.
- **Built as a job run by the scan worker** (approach 2 below).
- **Keep it simple.** This is a rare repair, maybe once a year, for a move whose
  statuses came out wrong. It only replays processed scans that belong to that
  move. It overwrites whatever those scans' rules write (the move's rows and
  the assets' own status and location), with no check for newer activity
  elsewhere. It starts from the current state, with no reset.
- **Only the last 24 hours.** Scans older than 24 hours are never reprocessed.

## Approaches considered

1. **In the web request.** Dry run = run the replay in a transaction and roll
   back; Apply = run and commit. Simplest (no table, no worker change; the
   portal status-edit path already runs rules in a request). Rejected: a large
   move (thousands of RFID reads) can exceed the request/proxy timeout, and the
   live scan worker keeps processing new scans for the same assets during the
   replay, so order can break.
2. **A job in the scan worker. Chosen.** The page creates a reprocess job; the
   scan worker runs it between its normal batches. Only one scan worker is
   ever active (it holds the lock in `scans/active.py`), so no worker-processed
   scan lands mid-replay and the oldest-to-newest order holds. Costs a small
   job table, a polling page, and a hook in the worker loop; handles any move
   size; same pattern as the import, report and wiki workers.
3. **A command-line script only.** Cheapest; dropped because Jimmy asked for an
   option with a review before anything changes.

## Part 1 — scans update the move they name (worker / engine change)

Today: `status_rules/engine.py` `_build_context`, for an asset scan that isn't
off-move and has no `initiative_asset` anchor, picks the in-progress,
unarchived move holding the asset nearest its scheduled start.

New rule for an asset scan that is not off-move and has no explicit anchor:

- **The scan names a move** (`scan.initiative_id` is set): `ctx.initiative` is
  that move; `ctx.initiative_asset` is the asset's row on it
  (`initiative_assets` where initiative and asset match). The move's status
  and archived state don't matter.
- **The asset isn't on that move:** `ctx.initiative` is the named move,
  `ctx.initiative_asset` is None, and the move-side actions skip with a new
  reason **`asset_not_on_scan_move`**, not `no_active_initiative`. No fallback
  to guessing another move: the scanner said which move this was.
- **The scan names no move:** unchanged, the in-progress guess.
- **Off-move sightings** and **portal edits** (anchored by `initiative_asset`)
  are unchanged; both already use a named move.

Actions that skip on a missing move row
(`set_initiative_asset_status`, `set_initiative_asset_verified`,
`set_asset_location_from_initiative`) need to tell the two cases apart; the
engine sets a flag on the context (builder's choice how) and the actions
return `asset_not_on_scan_move` when the scan named a move.

Portal: add the reason to `SKIP_REASONS` in
`portal/src/components/statusRules/ExecutionDetail.tsx`:
`asset_not_on_scan_move` → "The asset isn't on the move this scan was for".

`record_asset_status_edit` (bulk update, asset page; no anchor, no
`initiative_id`) keeps guessing, unchanged.

## Part 2 — Reprocess scans

### Which scans

For move M: `processed_scans` where `initiative_id = M`, `raw_scan_id IS NOT
NULL` (device scans; portal edits have none, the same test
`catalog._is_presence_read` uses), `off_move = false`, `archived_at IS NULL`,
`status IS NOT NULL`, and `scanned_at` within the **last 24 hours** of when the
job runs (Jimmy: nothing older is ever reprocessed), ordered by `scanned_at`,
then `processed_at`, then `id`.

Off-move sightings are left out (my call: they belong to some other move's
asset, and the rules they run are the off-move alarm's, which are
notification-shaped).

### What runs

Each scan goes through `apply_rules` exactly as a live scan would (Part 1's
context, so anchored to M), with:

- **Send a notification never runs.** The action is recorded as skipped with
  reason `not_sent_on_reprocess` → "Not sent during a reprocess".
- `Asset.last_seen_at` untouched (a replay isn't a new sighting).
- `matched_on` taken from the scan's stored `match_trace.matched_on` (the
  worker's original value), so the replayed execution's match entry reads the
  same as the first one.
- Every other action runs: asset status, location, container status/audit,
  verified flags. Final state = what the scans say in time order.

Asset watches are not suppressed: the notification worker's minute check
compares each watch's baseline with the committed result, so a watch fires
once on the final state of an Apply, as for any other change. A dry run
commits nothing, so it fires nothing.

### Job

New table `scan_reprocess_jobs` (migration 0136):

| column | type | note |
|---|---|---|
| id | uuid pk | |
| initiative_id | uuid FK initiatives, CASCADE | the move |
| mode | text | `dry_run` or `apply` |
| status | text | `queued`, `running`, `done`, `failed` |
| created_by | uuid FK people | |
| scans_total / scans_done | int | progress |
| results | jsonb null | the review (below) |
| error | text null | rule name + reason on failure |
| created_at / started_at / finished_at | timestamptz | |

`status_rule_executions` gains `reprocess_job_id` (uuid FK
`scan_reprocess_jobs`, SET NULL), set on every execution an **Apply** writes.
A dry run's executions roll back with everything else.

Only one job runs at a time (the worker runs them one by one). The API
refuses a new job for a move that already has one queued or running
(409 `reprocess_in_progress`) — my call.

### Worker

In `scans/worker.py` `run_forever`, while holding the lock, before each
`run_once`: claim the oldest queued reprocess job (`FOR UPDATE SKIP LOCKED`),
run it to the end, then carry on with normal batches. Raw scans arriving
meanwhile wait in `raw_scans` and are processed after. Paused (read-only
maintenance mode) and standby workers claim no jobs.

Running a job:

1. Mark running; count the scans (`scans_total`).
2. One session, one transaction. Snapshot the **before** state of every
   asset the scans touch: its row on M (status, source/destination verified),
   and the asset (status, site, location_detail).
3. Replay the scans in order; update `scans_done` every N scans through a
   separate short session so the page can poll (builder picks N; ~100).
4. Snapshot the **after** state; build `results`.
5. Dry run: roll back, save `results`, mark done. Apply: commit (the replay
   and the job's results/status together), then write one audit entry
   (`entity_type "initiative"`, action `scans_reprocess`, scans replayed,
   assets changed, job id).
6. A `RuleExecutionError` (or any error): roll back, mark failed with the
   rule's name and reason; nothing changed. Error executions are stamped as
   the worker does today for a failed live scan.

Portal status edits run in API requests, not the worker, so the worker lock
doesn't stop one landing during a replay. Row locks serialize them; a hand
edit during an Apply is accepted risk for a developer tool (documented in the
page hint).

### Results (the review)

`results` jsonb:

- counts: scans replayed, assets touched, assets changed, assets unchanged,
  hand edits overwritten, executions written, actions skipped by reason.
- `changed`: one entry per asset whose before ≠ after: asset id, name,
  serial; move status before → after; asset status before → after; location
  (site name + detail) before → after; verified flags before → after when
  they differ; `hand_edit_overwritten` true when the asset has a portal edit
  on M (a `processed_scans` row with `initiative_id = M`, `raw_scan_id IS
  NULL`) later than its last replayed scan.

Containers a replay changes (status, audit) are counted, not listed (my
call; the reported problem was asset statuses on the move).

### API

All behind `require_permission("devtools", ...)` (view for reads, change for
creating jobs — builder matches what Matching rules uses).

- `POST /dev/scan-reprocess` `{initiative_id, mode}` → the job (202).
- `GET /dev/scan-reprocess/{id}` → the job with progress and results.
- `GET /dev/scan-reprocess?initiative_id=` → that move's latest job, so the
  page reopens on it.
- The move picker uses the existing initiatives list endpoint; it lists every
  unarchived move with a count of device scans naming it (builder may add the
  count to a small dedicated endpoint instead).

### Portal

New `/dev/reprocess-scans` (ProtectedRoute `devtools`), listed on the
Developer tools page under Matching rules: "Run a move's device scans through
the status rules again, oldest first, after reviewing what would change."

```
Developer
Reprocess scans
Run a move's device scans from the last 24 hours through the current status
rules again, oldest first. Portal status edits aren't replayed; notifications aren't sent.

[ Move ▾  test (In progress) · 70 device scans in the last 24 h ]   [ Run dry run ]

Dry run · 70 scans · 10 assets would change · 0 unchanged · 0 hand edits overwritten
┌────────────────┬──────────────┬─────────────────────────┬──────────────────┬──────────────┐
│ Asset          │ Serial       │ Move status             │ Asset status     │ Location     │
├────────────────┼──────────────┼─────────────────────────┼──────────────────┼──────────────┤
│ test-server-01 │ 59908a       │ Loaded in system → In … │ — (unchanged)    │ — (unchanged)│
│ …              │              │                         │                  │              │
└────────────────┴──────────────┴─────────────────────────┴──────────────────┴──────────────┘
                                                        [ Apply to move… ]
```

- Move picker: the house ComboBox. Status labels from the status values the
  rest of the portal uses.
- While a job runs: progress ("Replaying 40 of 70 scans…"), polled every ~2 s;
  the button is disabled.
- Results: summary line, then a DataTable of changed assets (before → after per
  cell, "—" when unchanged; a "Hand edit overwritten" amber chip in its own
  column when set). Skipped-action counts by reason under the table, in the
  same plain words as the Executions tab.
- **Apply to move…** opens a confirm modal with the house report header
  (eyebrow "Reprocess scans", title "Apply to <move>", one-line description:
  "Replays 70 scans and changes 10 assets. This can't be undone.") and Apply /
  Cancel always visible. Apply creates an `apply` job; the page shows its
  progress and then its actual results (which can differ from the dry run if
  scans arrived in between; the summary says "Applied").
- Executions tab: rows with `reprocess_job_id` get a neutral "Reprocess" chip
  next to the result chip; Raw shows the field.
- Follows light/dark theme; themed slim scrollbars on any sideways-scrolling
  table.

## Known limits (accepted)

- The replay starts from today's state. A rule with a condition on a status is
  checked against the state at replay time, and "mark verified" never clears a
  flag. The page hint says outcomes can differ for rules with conditions.
- A replayed scan of an asset in a container takes its location from the
  container the asset is in **now** (`_build_context` reads current
  `container_assets`), not the one it was in when scanned.
- An Apply holds row locks on the move's assets for its whole transaction;
  portal edits to those assets wait until it finishes.

## What's left to the builder

- How `_build_context` flags "the scan named a move" for the actions.
- Progress update cadence, and the session used to write it.
- Exact API paths and schemas, within the shape above.
- Whether the move picker's scan count comes from a new endpoint.
- Test layout. Required: engine tests for the named-move rule (Planned move
  updated; asset not on named move → `asset_not_on_scan_move`; no move →
  guess unchanged; off-move and portal edits unchanged); worker tests for the
  job (order, notify not sent, dry run rolls back, apply commits and marks
  executions, rule failure leaves nothing changed, hand-edit flag, the worker
  doesn't run batches mid-job); portal tests for the page and the Executions
  chip. Use the existing scan worker test fixtures.

## Calls I made (for Jimmy to check)

- Off-move sightings are not replayed.
- Scans that name no move are out of scope.
- Containers changed by a replay are counted, not listed.
- One job per move at a time; a second request is refused.
- A dry run writes no audit entry; an Apply writes one.
- The Executions log marks replays with a "Reprocess" chip.
- `matched_on` for a replayed execution comes from the scan's stored trace.
