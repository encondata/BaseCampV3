# API code review, 2026-12-22

Scope: every Python file in `api/src/serversherpa` (445 files, 119,000 lines) at commit `03857e7f6`. Paths below are under `api/src/serversherpa/` unless they start with another folder.

How it was done: nine reviewers each read one area in full. I then checked the serious claims again, in the code or with a small script. **[checked]** means I confirmed it myself; the rest were confirmed by the area's reviewer only. No code was changed, no database was touched, and the test suite was not run.

Not repeated here: the performance findings already tracked as SS-542 to SS-559.

**Status, 2026-12-22:** the 14 findings in section 1 are fixed on branch `api-review-fixes`, together with the few in sections 2 to 4 marked **Fixed**. Line numbers are those of `03857e7f6`. Every finding has a Harbor Master card tagged `code-review` (SS-562 to SS-674), except the laptop sync (section 3, item 2), which is a comment on SS-551. Decisions made on the way:

- An older scan never overwrites a newer status, site or location.
- A crate is on one truck at most. The portal and the truck import move it, as the kiosk does.
- A label is out of date when a value printed on it, or its template, has changed since it was made.
- Client and vendor logins can't change their own tier, status or account manager.

## 1. Fix first

| # | Where | What goes wrong | Fixed in |
|---|---|---|---|
| 1 | `imports/worker.py:331`, `imports/jobs.py:36` | **[checked]** An import interrupted by a restart stays "running". Stuck jobs are only looked for when the worker starts, and only if they are over 10 minutes old. A later restart, even days later, runs the import again. That resets every roster row to `loaded_in_system` and rewrites racks and RUs from the old sheet (`imports/move_assets.py:239`). Fix: sweep every minute like the other workers, and fail a job that has been stuck for hours instead of re-running it. | 51eb85924, ac94e3ef9, 23f1fa59f, eff6b4f80 |
| 2 | `scans/worker.py:160`, `api/routes/kiosk.py:1811` | **[checked]** A resent kiosk scan is processed twice. The duplicate guard is on `raw_scans`, but the worker deletes that row once it matches. If the kiosk never got the first reply, its resend is stored as new and the rules run again. Fix: a unique index on `processed_scans.client_scan_id`, and drop a raw scan whose id is already processed. | 62b895510 |
| 3 | `status_rules/catalog.py:171` | **[checked, needs a decision]** Status rules never compare scan times. A kiosk that was offline all morning can overwrite this afternoon's status when it uploads, and so can an old unmatched scan that finally matches. I found no document saying this is intended. | 0a9e2335b, 7c47a3285 |
| 4 | `api/routes/kiosk.py:2586`, `api/routes/trucks.py:548`, `api/routes/trucks.py:598`, `trucks/bulk_import.py:479` | **[checked, needs a decision]** The portal and the truck import can put one crate on two trucks. The kiosk assumes one and picks either. Loading the crate onto the second truck can then fail with a 500 on every retry, and unloading can be refused naming the wrong truck. Fix: one shared "put crate on truck" step that moves the link. | e5c1c060e, c08f15c3a, 9a457d5c9, 16cc20ef9, c7dfd52b6 |
| 5 | `api/routes/stakeholders.py:733` | **[checked]** Removing a contact skips the rank check that adding and editing have. A client admin can remove the owner of their own organization. | 0d278fc52 |
| 6 | `labels/generate/runner.py:220` | **[checked, needs a decision]** Changing a server's rack, RU or name never marks its label out of date. Generating again skips it, and Print Labels shows the old label as Ready. The label spec put this off on purpose. Fix: skip only when the stored values also match. | 22aa11a07, 14c77df22, 06abcf061, 8b400da3c |
| 7 | `reports/worker.py:139`, `reports/move_report/render.py:125` | **[mechanism checked]** Move Report and Move Scan History PDFs have no size limit, and the 300 s timeout can't stop the render. The reviewer measured 71 s and 3 GB of memory for 3,000 assets, so 10,000 is unlikely to finish. The project plan report already solves this with a separate process that can be killed. | f80893137, 5ac120f62 |
| 8 | `reports/jobs.py:26` | **[checked]** A report that crashes the worker is put back in the queue every 15 minutes with no attempt limit. Stopping it takes a manual database edit. | f80893137, 5ac120f62 |
| 9 | `reports/move_scan_history/gather.py:159` | **[checked]** Move Scan History counts an asset's scans from its other moves, and off-move sightings. A server reused on a new move can show as complete before work starts. | 26a1cd319, cae8f9153 |
| 10 | `imports/bulk.py:159` | **[checked]** The asset Excel export freezes the whole API. Its time grows with the square of the row count: 14 s for 8,000 rows on this Mac. A corrected loop took 0.5 s for the same rows. Fix the loop and run it off the event loop. | 64f665138, 97c6e0dcb |
| 11 | `devtools/cascade.py:47` | **[checked]** Cascade delete and force delete always fail for a client or partner with contacts, although the preview says they will work. The database rules on `person_roles` and `contact_profiles` are missing from the models, so the preview can't see them. | 4b9e9b473, 16d961a06, d9eb3eb3f |
| 12 | `api/routes/devtools.py:542` | **[checked]** You can delete the snapshot that an active DB Testing session needs. Revert then fails and the test changes stay for good. | 4b9e9b473, d9eb3eb3f |
| 13 | `api/routes/scans.py:219` | **[checked]** Home's "today", 7-day and 14-day scan counts include only scans that did not match, because matched ones move to another table. | 26a1cd319, cae8f9153 |
| 14 | `system/db_logging.py:38`, `system/db_logging.py:162` | **[checked]** Real errors can be dropped from the log. Each photo link writes 22 debug records into the log queue before the level filter runs, and a full queue drops its oldest entries. Fix: filter in `emit` and quiet botocore. | bfe26522d |

## 2. Other bugs

### Kiosk, devices and scans
- **[checked]** `api/routes/kiosk.py:2426`: a Dock Station pass sent late puts a server back in a crate after someone unpacked it. Medium.
- **[checked]** `api/routes/kiosk.py:1980`: RFID enroll misses a tag stored without its leading zeros, so one tag can belong to two servers. Medium.
- **[checked]** `api/routes/kiosk.py:2277`: two devices packing the same server at once gives a 500. Medium.
- **[checked]** `scans/matching.py:122`: a barcode of `0012345` is read as Asset ID 12345 before the serial is tried. A number too long for the database errors on every retry. Medium.
- **[checked]** `scans/reprocess.py:217`: a replay can use rules up to 60 seconds old, so a dry run right after a rule fix can look unchanged. Medium.
- **[checked]** `api/routes/kiosk.py:2574`: truck loading refuses an inactive scan type; every other route accepts it. Low.
- `api/routes/devices.py:203`: a duplicate MAC or a deleted site gives a 500. Low.
- **Fixed** in 0a9e2335b. **[checked]** `status_rules/catalog.py:265`: a late scan moves a container's last audit time backward. Low.

### From-To import
- **[checked]** `imports/move_assets.py:144`: "no", "N", "false", "0" and "n/a" under Vendor Involvement are all saved as yes. Medium.
- **[checked]** `imports/move_assets.py:73`: a cell reading `nan` is accepted as an RU. The reviewer showed the placement check then fails, after the rows are saved, and keeps failing for that move. Medium.
- **[checked]** `imports/move_assets.py:176`: the serial lookup doesn't exclude archived assets, and any duplicate can win. An archived asset's scans never match. Medium.
- **[checked]** `imports/move_assets.py:120`: an RU such as `U12` or `12U` is dropped with no note. Low.
- **Fixed** in 51eb85924 for an import the worker runs again; uploading the file again can still do it. `imports/move_assets.py:244`: a re-run import can create second copies of assets that have no serial. Low, but more likely once finding 1 is fixed.

### People, time and access
- **[checked]** `api/routes/workers.py:295`, `api/routes/workers.py:129`, `api/routes/stakeholders.py:925`: the blacklist reason is sent to vendor logins. Internal notes are hidden from them. Medium.
- **[checked]** `api/worker_edits.py:335`, `people/bulk_import.py:938`: taking a worker off the blacklist turns their login back on, even if it had been disabled for another reason. Medium.
- **[checked]** `api/routes/auth.py:155`, `api/routes/auth.py:386`: a password that expires mid-session locks the person out on reload. The spec says nothing should happen until the next sign-in. Medium.
- **[checked]** `api/routes/time.py:456`: correcting a rejected time entry leaves it rejected, and it can't be approved. Medium.
- **Fixed** in 0d278fc52. **[checked]** `api/routes/stakeholders.py:430`: client logins can change their own tier, status and account manager. Medium.
- `api/routes/time.py:485`: null values or times without an offset give a 500. Low.
- **[checked]** `api/routes/time.py:316`: an open shift older than the newest 20 entries shows as "not clocked in". Low.
- **[checked]** `api/deps.py:242`: a session that must change its password can still reach three unrelated routes: `/kiosk/labels/test-render` and the matching-rules check and test run. Low.
- `api/routes/access.py:488`, `api/routes/workers.py:224`: an unknown person, or a list as the import body, gives a 500. Low.
- `api/routes/users.py:362`: a worker login created from Users can't see its own worker record. Low.
- `api/routes/time.py:302`: a break of 0 is refused on a shift under one minute. Low.

### Initiatives, assets, sites and AI
- **[checked]** `api/routes/initiatives.py:1260`: the audit entry for a roster edit doesn't say which asset was edited. The people and link edits (`:851`, `:984`) have the same gap. Medium.
- **[checked]** `api/routes/warehouse.py:162`: a crate's contents leave out any asset whose own site isn't this warehouse. Medium.
- **[checked]** `api/routes/containers.py:418`: an archived crate still holds its assets, so adding one to another crate is refused. Medium, needs a decision.
- `ai/client.py:66`: a malformed reply from the model gives a 500 instead of a retry. Medium when the assistant is on; it is off by default.
- **[checked]** `api/routes/audit.py:45`: "load more" can repeat or skip rows that share a timestamp. Low.
- `sites/bulk_import.py:428`: naming a client twice in one cell passes the preview, then fails the import. Low.
- `api/routes/sites.py:368`: an unknown partner gives a 500. Low.
- `ai/tools.py:206`: the assistant counts archived assets that the Assets page hides. Low.
- `api/routes/ai.py:50`: a long reply or a long chat blocks further messages. Low.

### Labels
- **[checked]** `labels/tokens.py:19`: in an older design converted to code, a name such as `SRV_DB01` prints corrupted. Medium.
- **[checked]** `labels/templates_tree.py:901`: restoring a version from before Change size brings back the old canvas size. Medium.
- **[checked]** `labels/generate/jobs.py:57`: stopping the worker mid-run blocks that move's label runs for up to 15 minutes. Medium. Don't re-queue every running job at start-up: two-slot environments have two label workers on one database.
- **[checked]** `api/routes/labels.py:2081`: the font library shows fonts used by builder templates as unused. Medium.
- `labels/generate/runner.py:409`: Cancel is missed on runs under 200 labels. Low.
- **[checked]** `labels/generate/runner.py:283`: "Labels are ready" is sent even when every label failed. Low.
- `labels/templates_tree.py:776`: changing the printer language doesn't bump the version. Low.
- `api/routes/labels.py:2141`: storage failures on the font routes give a bare 500. Low.
- `api/routes/labels.py:2010`: the generated label list reports the template's current version, not the one used. Low.
- `api/routes/labels.py:1936`: the preview counts labels for assets no longer on the move. Low.
- `api/routes/labels.py:1024`: two people saving the same older template at once gives one of them a 500. Low.

### Reports and notifications
- **[checked]** `reports/timesheet/gather.py:257`: the By day hours include rejected entries that every total leaves out. Medium.
- `reports/move_scan_history/xlsx.py:82`, `reports/site_move_survey/fill.py:143`: a control character in an asset name fails the report, and a name starting with `=` becomes a live formula. Medium.
- **[checked]** `reports/move_report/__init__.py:49`: "Generated" is stamped in server time (UTC), so an evening report can show tomorrow's date. The survey and container label file names do the same. Medium.
- **[checked]** `mail/delivery.py:145`: an unreachable mail server holds up phone alerts and device-offline alarms for minutes. Medium.
- **[checked]** `notifications/worker.py:332`: a database outage at the wrong moment stops the worker. Medium.
- `reports/site_move_survey/photos.py:37`: phone photos can appear sideways. Low.
- `reports/learning_compliance/gather.py:41`: the People count is wrong for the all-initiatives report. Low.
- `notifications/requests.py:138`: two admins can both decide one request. Low.
- `reports/timesheet/gather.py:212`: a false Overlap flag on the night clocks go back. Low.

### Project plans
- **[checked]** `plans/engine.py:636`, `plans/service.py:333`: on a manual task, an actual finish overwrites the finish the user typed. Clearing it doesn't bring the typed date back, and undo is refused on a locked plan. Medium.
- **[code path checked]** `plans/mspdi.py:857`: if an MS Project file lists a holiday both ways the format allows, the file's whole calendar is dropped. Whether real exports do this is likely but not proven; test with a real file. Medium.
- **[checked]** `plans/ops_tasks.py:287`: a finished task that becomes a summary keeps its actual dates, and they come back when it is a plain task again. Medium.
- `plans/ops_tasks.py:486`: a start and finish typed on a weekend silently become a zero-length milestone. Medium.
- `plans/ops_inverse.py:463`: undoing a % edit after someone else finished the task leaves mismatched dates. Low.
- **[checked]** `plans/engine.py:510`: a summary can round up to 100% while a subtask is open. Low.
- **[checked]** `plans/excel.py:970`: a milestone with a blank duration imports as a one-day task. Low.
- `plans/excel.py:125`: constraint and actual-date columns are exported but silently ignored on import. Low.
- `plans/ops_tasks.py:489`: typed dates skip the 10-year limit, and later undos then fail. Low.
- `plans/ops_tasks.py:234`: a restored task loses who created it and when. Low.

### Wiki
- **[checked]** `api/routes/wiki/nodes.py:249`: an editor can mark their own page private, publish it without the approval the library requires, then turn private off. They can also give themselves permanent manager access this way. Medium to high.
- **[checked]** `wiki/trash.py:140`: restoring a page whose restricted folder is also gone puts it at the library's top level, readable by everyone in the library. Medium.
- **[checked]** `api/routes/wiki/exports.py:134`: whole-library exports are never re-checked, so someone who lost access can still download theirs. Medium.
- **[checked]** `api/routes/wiki/internal.py:148`: in read-only mode a developer can edit a page live, but every save is refused. Medium.
- `wiki/worker.py:174`: about 90 seconds of storage trouble marks previews as failed for good. Medium.
- `api/routes/wiki/spaces.py:344`: the permission picker can't find a person by full name. Medium.
- `api/routes/wiki/trash.py:57`: an editor who trashes their own private page can't get it back. Medium.
- `wiki/pages.py:71`: some invalid characters give a 500. Low.
- `api/routes/wiki/share_links.py:107`: managers can't revoke public links once a library is archived. Low.
- `api/routes/wiki/serialize.py:149`: a folder with only a restricted child shows an expander that opens empty. Low.
- `wiki/tree.py:507`: a copied file keeps the original's version note. Low.

### Learning, system and developer tools
- **Fixed** in 4b9e9b473. **[checked]** `api/routes/devtools.py:247`: force delete blanks links the database would have deleted. Learning codes and asset watches survive with a different meaning. Medium.
- **[checked]** `api/routes/initiatives.py:473`: training due dates don't move when a move's start date changes. Medium.
- **[checked]** `devtools/testing/runner.py:177`: a brief storage error at the start of a revert makes it fail for good. Medium.
- **[checked]** `system/env_file.py:84`: the Environment tab writes values without quotes, so `abc #def` is read back as `abc`. Medium.
- **[checked]** `system/forwarders.py:86`: TCP and TLS syslog have no timeout, so one bad host can hang the log service. Medium.
- **[checked]** `api/routes/devtools.py:761`: "Keep changes" after a testing session rolls back other admin settings, such as read-only mode. Medium.
- `api/routes/system.py:670`: the live log tail can skip lines. Low.
- `api/routes/system.py:773`: the Environment tab errors on deployed stacks. Low, not run.
- `learning/quiz.py:291`: turning off a language blocks editing questions already translated into it. Low.
- `learning/assign.py:142`: a very large `validity_days` causes an error. Low.

## 3. Speed

1. **Fixed** in 64f665138. **[checked]** `imports/bulk.py:159`: the export freeze, finding 10 above. The site, truck, worker and team exports share this code.
2. `api/routes/kiosk.py:1135`: each laptop's sync of a 10,000-server move sends about 12 MB and holds the API for at least 0.2 s, every five minutes.
3. **[constants checked]** `scans/worker.py:64`: unmatched scans are retried 50 at a time every 15 minutes, so 10,000 take about 50 hours. Better: retry the matching scans as soon as a tag or serial is saved.
4. **[checked]** `api/routes/initiatives.py:1025`, `racks/recheck.py:30`: every roster load also fetches the full uploaded From-To row for each asset and never uses it.
5. `reports/move_report/racks.py:33`: the Move Report starts one process per rack and sends each the whole roster. About 70 s for 1,000 rack pages.
6. **[checked]** `labels/generate/runner.py:168`: generated labels have no index that starts with the move, so Print Labels and Bulk Print scan every past move's labels.
7. **[checked]** `db/models.py:2614`: opening a wiki folder loads the full extracted text of every file, and every page view loads the whole live-editing document. Mark those columns deferred.
8. `wiki/search.py:314`: wiki search makes two database trips per result, on every pause in typing.
9. **[checked]** `api/routes/audit.py:45`: the default audit view has no matching index. Home loads it too.
10. `api/routes/kiosk.py:1528`: the off-move alarm list loads the client's assets twice, every five minutes per laptop.
11. `learning/assign.py:402`: the training dry run costs about 8 queries per person; a batch version already exists.
12. `learning/library.py:287`: learning lists load full document bodies to show summaries.
13. `api/routes/client_groups.py:102`: saving a client group re-matches the client's whole roster two or three times.
14. **[checked]** `plans/ops_inverse.py:430`: large plan imports and undos slow down with the square of the task count: 5.7 s at 10,000 tasks. A set and a dict fix it.
15. `api/bulk_routes.py:42`, `api/routes/assets.py:175`: uploaded spreadsheets are parsed on the event loop, up to 0.7 s for 10,000 rows.
16. **[checked]** `services/totp.py:321`: checking or creating backup codes holds the API for about 0.2 s.

## 4. Function documentation

**Coverage:** 2,414 of 4,935 functions have a docstring (49%). Of the 731 HTTP route functions, 268 do (37%). Every module has a header. Lowest: `racks` 12%, `spec_lookup` 12%, `ai` 21%, `matching_rules` 24%, `devtools` 29%. Highest: `notifications` 77%, `wiki` 68%.

The docstrings that exist are usually detailed and accurate. These are wrong, most harmful first:

1. **[checked]** `devtools/cascade.py:236`: "every row the cascade would destroy". Rows the database removes further down are never listed. People rely on this before an irreversible delete.
2. **Fixed:** it is harmless now. **[checked]** `api/routes/kiosk.py:1680`, `db/models.py:1121`, `kiosk/src/lib/outbox.ts:12`: say a resent scan is harmless (finding 2).
3. **Fixed. [checked]** `imports/worker.py:20`: says the next restart picks up an interrupted import and gets the same result (finding 1).
4. **Fixed:** it is true now. **[checked]** `api/routes/kiosk.py:2586`: says the portal treats a crate as being on one truck. It doesn't (finding 4).
5. **Fixed. [checked]** `db/models.py:2111`: says a label's `stale` flag is set by regeneration. Nothing ever sets it (finding 6).
6. `api/routes/kiosk.py:1123`: says the asset sync is "well under a megabyte" and runs once per setup. It is about 12 MB at 10,000 servers, every five minutes.
7. **[checked]** `api/deps.py:441`, `api/deps.py:449`: two functions contradict each other on how the proxy reports a caller's address.
8. **[checked]** `api/routes/wiki/internal.py:61`: "none of whom is a developer" is false.
9. **[checked]** `plans/service.py:307`: "the stored duration never disagrees with the dates" is false for a manual task with an actual finish.
10. `plans/ops_progress.py:11`: "a % edit never moves a task" is false.
11. `system/registry.py:1`: says every process sends a heartbeat. The certificate worker doesn't, so a dead one isn't shown.
12. **Fixed. [checked]** `api/routes/scans.py:226`: doesn't say that matched scans are left out (finding 13).
13. `reports/registry.py:15`, `api/routes/reports.py:63`: name the survey as the only report with spreadsheet output or option checks. Several have them.
14. `db/models.py:1095`, `db/models.py:1611`, `db/models.py:2181`: call the scan matcher, asset import and email notifications "future". All have shipped.

**Functions that most need a docstring:** `process_raw_scan` (`scans/worker.py:116`), `_apply_row` (`imports/move_assets.py:222`), `run_import` and its nested `_one_row` (`imports/move_assets.py:313`), `process_run` (`labels/generate/runner.py:294`), `move` (`api/routes/wiki/nodes.py:367`), `recheck_placement` (`racks/recheck.py:30`), `update_truck` (`api/routes/trucks.py:560`), `_device_query` (`api/routes/devices.py:65`) and `preview_rows` (`people/bulk_import.py:491`).

## 5. Cleanup

1. **Copies that have already drifted and caused bugs above.** Fix these with the bug:
   - the stuck-job sweep, copied into six workers (finding 1)
   - "what happens to this reference" in `api/routes/devtools.py` and `devtools/cascade.py` (finding 11)
   - PDF rendering, cell cleaning and time stamps across the reports (finding 7)
   - the scan write in RFID enroll, packing and truck loading
   - blacklist and login handling in `api/worker_edits.py` and `people/bulk_import.py`
   - two spreadsheet parsers, `imports/parsing.py` and `imports/bulk.py`
2. **Files and functions too long to follow:** `api/routes/kiosk.py` (3,479 lines), `api/routes/labels.py` (2,639), `_make_org_router` (677 lines in one function), `run_import` (350) and `preview_rows` in `people/bulk_import.py` (242). Splitting `_make_org_router` would have made finding 5 easy to see.
3. **Small helpers to share:** `_people_names` (3 copies), `_site_names` (2), `_require_global` (3), "highest rank of a person" (4), `parse_bool` (2), `parse_row_list` (2), and `_err` (about 35).
4. **Unused code [checked: no caller in the API]:** `needs_rehash` in `security/passwords.py`, `ErrorOut` in `api/schemas.py`, and `_SKIP` in `status_rules/catalog.py`. The settings `log_level` and `sentry_dsn` in `config.py` are never read.
5. **Used only by tests:** `is_rfid_station`, `parse_xlsx` in `plans/excel.py`, `SiteCtxInput`, and `render_pdf` in `reports/move_report/render.py`. The unlimited `GET /scans/raw` and `POST /initiatives/{id}/assets` routes also have no portal caller.
6. **Lint:** only small leftovers, such as three unused imports (`api/routes/devtools.py:49`, `assets/merge.py:8`, `status_rules/catalog.py:15`).

## 6. What held up

- All 743 routes either check who is calling or are public on purpose. No path hides another, and no edit forgets to save.
- No client-scope leak in initiatives, assets, search, wiki search, comments or notifications.
- The scan worker's parallel lanes and single-active lock, the rack placement rule, the label sizing math, the plan scheduler (about 15,000 random plans, no broken links), the certificate worker and the live notification hub.

## 7. Found while fixing

None of these is fixed, except the one marked **Fixed**. The slow kiosk clock is a side effect of the fix for finding 3. The others were there before.

- `api/routes/kiosk.py`: a resent RFID enroll, pack or truck action is applied again, even if someone changed the same thing in between (SS-626).
- **Fixed** on branch `org-roles`. `access/resolver.py`: a person with roles at two organizations has the higher role at both (SS-675). Decided 2026-12-23: each role counts only at its own organization.
- `status_rules/recency.py`: a kiosk whose clock is slow dates its scans too early, so they can be skipped as older than another kiosk's. Kiosks don't send their clock, so the API can't tell.
- `assets/bulk_update.py`: a bulk update can deadlock with a scan of one of its servers when a rule can write to the crate. One of the two is rolled back whole. The lock order fix (7c47a3285) makes this possible in one more case, because a scan now locks the crate even when the rule that writes it turns out not to apply (`status_rules/engine.py:252`).
- `api/routes/assets.py:451`, and the result of a failed bulk update: show the raw database error text.
- `api/routes/kiosk.py:2978`: another move's kiosk can clock out a shift whose own move was deleted.
- `imports/move_assets.py:487`: the servers of a deleted client are taken over by the next From-To import.
- A contact whose client was deleted can still sign in and read old notifications.
- `api/routes/status_provenance.py:173`: the status detail can cite a scan from another move (staff only).
- `api/routes/stakeholders.py:840`: the Client Dashboard's 7-day activity counts hand edits and off-move sightings, and leaves out unmatched scans.
- `devtools/testing`: a backup deleted during a testing session comes back without its file after a revert.
- `devices/api/migrations/env.py`: still runs all pending migrations in one transaction with no lock timeout, on a database both slots share.
