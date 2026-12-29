# Raw F-Ts in the import, remembered per move, with an "FT updated" record

Date: 2026-12-28. Tracker: Harbor Master SS-507 (its original text, the stepped
page and "import into a move", was built 2026-10-06; the card needs rewording).
Status: approved by Jimmy 2026-12-28.

Items marked **(call)** are our proposals, not something Jimmy asked for.

## Intent

Clients send From-To (F-T) spreadsheets in their own layout. The layouts are
close to standard, so most columns should match themselves. The same client
then sends updated versions of the F-T for the same move, usually with new
locations for servers. Today a person converts the file in a separate tool,
matches it from scratch each time, and an updated F-T resets the status of
every asset it lists.

After this change a person drops the client's file on the move, matches it
once, and every later version imports the same way. Assets that have already
progressed keep their status and carry a record of what the new F-T changed.

## Goals

1. Import assets and Create a move in steps accept a client's raw F-T.
2. Better suggestions for the columns clients really send.
3. The matches are remembered per move and reused without asking.
4. Client DATA, MGMT and IP columns are never stored unless a person matches a
   DATA or MGMT column on purpose. This covers the database and the uploaded
   file we keep.
5. Every other skipped column is kept in `initiative_assets.raw_ft`.
6. An updated F-T never moves an asset's status backward, and records when it
   changed the asset, what changed, and whether the destination changed.

## Non-goals

- Showing "FT updated" on the web, Android or iOS kiosks. The fields are stored
  so this can follow.
- Removing assets that are missing from an updated F-T. They stay on the move,
  as now.
- Remembering matches per client. Jimmy: per move matches what we see.
- Cleaning up F-T files and `raw_ft` values stored before this change.
- Changing an existing asset's name, make or model from an updated F-T. The
  importer only sets those when it creates the asset, and that stays.

## What would make this a failure

- A client's switch ports, management ports or IP addresses reach our database
  or file storage because someone skipped a column.
- An updated F-T silently puts an asset on a truck back to Loaded.
- Every asset shows "FT updated" after each new version, so nobody reads it.

## How it works today

- `POST /initiatives/{id}/assets/import-jobs` and the move setup draft's asset
  upload both store the uploaded file (`put_object`, `import_jobs.file_key`).
  Nothing deletes it by itself; only a developer running Database › Cleanup
  (`devtools/cleanup.py`) does. The worker reads it again at the check, the
  import, a re-check and a reprocess.
- `imports/parsing.py` reads the first sheet with the header on row 1. Known
  headers fill the import row; the whole row, unknown headers included, goes
  into `raw_ft`.
- `imports/move_assets.py::_apply_row` writes every field of an existing roster
  row, so a blank or missing column clears it, and sets the status to
  `loaded_in_system`. `status_at` is set to now.
- Convert Raw F-T (`portal/src/lib/ftConvert.ts`,
  `components/bulk/rawFt/*`) matches columns in the browser and builds a file
  in our template. Skipped columns are left out of it.
- `labels/fields.py` offers each `raw_ft` header as an `ft:<header>` label
  field. No portal page shows `raw_ft`.
- When a location field changes, `queue_location_refresh` already queues new
  labels if that setting is on. That keeps working unchanged.

## Approaches

1. **Matching built into both pages (chosen by Jimmy).** The page reads the file
   in the browser, shows the match step when it is needed, and uploads only a
   cleaned file. Both pages share the match step Convert Raw F-T uses. More
   portal work, because Import assets gains a step.
2. **Send the person to Convert Raw F-T and back.** Less to build, but they
   leave the page mid-task, which is awkward partway through creating a move.
3. **Match on the server.** Ruled out: the client's original file would have to
   be uploaded, and so stored, before anything is stripped.

## Design

### 1. Matching rules

Changes to `suggestMapping` / `keywordRules`:

| Their column | Suggested |
|---|---|
| Any rack / RU / position / pod column with the word `future` | the Destination column |
| A column with the word `ownership` (such as DCIM/Ownership) | Owner |
| Any DATA or MGMT column, numbered or not | Skip, even when it is spelled exactly like our template's |

Rack and RU are always separate columns in client F-Ts (Jimmy), so nothing is split.

Everything else keeps its current rule. A Data or Mgmt target can still be
picked by hand.

A column full of IP addresses (section 2) gets no suggestion, whatever its header
says, unless the header is one the importer accepts as ours. Racks are the
exception: their names can look like addresses (`14.2.3.10`), so Source Rack and
Destination Rack are still suggested **(call, added during the build)**.

### 2. Sensitive columns

A column is **sensitive** when its header, after `normalize`, is one of:

- **IP (checked first, so `MGMT IP` is an IP column):** any of the words `ip`,
  `ips`, `ipv4`, `ipv6`, or a word that starts with `idrac`, `ilo`, `ipmi` or
  `bmc` (`idrac_ip`, `iDRAC9`, `iLO IP`). Jimmy listed iDRAC and "IP"; the other
  names are the same thing on other makers' hardware **(call)**.
- **DATA:** the word `data`, or `data` joined to a number, with or without a
  number (`DATA 1`, `DATA1`, `Data Port`, `Data`). The one exception is `data`
  followed by `center` or `centre`, numbered or not.
- **MGMT:** any word starting `mgmt`, or the word `management`, with or without a
  number.

Run-together names count too: `HostIP`, `IPAddress`, `DataPort1`, `ManagementIP`
**(call, added during the build)**.

When in doubt the rule strips: a lost column can be matched or asked for again, a
stored one cannot be taken back **(call)**.

**Columns full of IP addresses (call).** A column whose filled cells are mostly
IPv4 or IPv6 addresses, whatever it is called, is also stripped when it is set to
Skip. Because this is a guess from the values, it keeps its picker and is saved if
a person matches it. Browser only. Placeholders such as `N/A`, `TBD`, `DHCP` and
`-` don't count as filled **(call, added during the build)**.

**Columns under a sensitive title (call, added during the build).** A column whose
own header says nothing (`Switch`, `Port`, or blank) is treated the same way when a
DATA, MGMT or IP title covers it: one merged over it in the header row or above,
one typed in a row above over the first column of its group, or the header to the
left of a blank one, which is what a CSV leaves of a merged header. A column of
ours keeps its match.

Not every such text above the header is a group's title. A typed one that says
more than `MGMT` or `Data Ports` does (`Data Migration 2026`) counts only when no
blank row stands between it and the header. And a cell alone in its row, over the
first column, is the sheet's title when it is merged over the whole table, or typed
and says more in the same way.

What happens to them:

- **DATA and MGMT:** stripped unless a person matches the column to one of our
  Data or Mgmt columns. Then it is saved as it is today, in `cable_info` and
  `raw_ft`.
- **IP by name:** always stripped. The match step shows the row as stripped, with
  no target picker.

Every other skipped column is kept.

**Held back stays held back (call, added during the build).** A person can say that
a second table is part of the list (section 3). A column that was held back before
that stays held back after it, within the same visit, even when the added rows make
it look harmless. It shows as Not saved, and a person can match it by hand.

**Server check (call).** Before `put_object`, the two upload routes refuse a file
that:

- has no Serial Number header on row 1 (it would fail later in the worker
  anyway, but only after being stored);
- has more than one sheet with data, our own Reference sheet aside (only while it
  holds nothing but our own text);
- has a sensitive column the importer does not recognize: 422
  `sensitive_columns`, naming the columns.

The portal never triggers these; they stop a raw file sent some other way from
being stored. The server cannot judge `Data 1`-`Data 6` and `Mgmt 1`-`Mgmt 2`,
which are real template columns, or an unhelpfully named column of IP addresses.
The browser and server rules need one shared list of test cases so they cannot
drift.

### 3. Which files need matching

The browser reads every dropped file. It is **already in our template** when the
header is on row 1, every filled header is one the importer accepts, Serial
Number is among them, and only one sheet has data (our own Reference sheet does
not count). Such a file has no match step. What is uploaded is still a rebuilt
workbook with only its cell values, so comments, links and hidden parts never
leave the browser **(call, added during the build)**.

**Exception:** when any Data or Mgmt column has values, the match step appears
with those columns set to Skip, so they are saved only if someone chooses to.

For these files only the Data and Mgmt choices are remembered, so the next version
passes too.

Anything else is a raw F-T and goes through the match step.

**A second table further down the sheet (call, added during the build)** ends the
first: nothing from its header row on is read, and the row's number is kept so the
page can say so.

A row with at least two filled cells is a header row when it has a label that names
an asset (`Hostname`, `Asset Name`, `S/N`, `Service Tag`). Without one, a row with a
value in it is an asset, never a header row. A value is a cell with a digit and no
space in it, unless it is a DATA, MGMT or IP name (`DATA1`). So `web-04`, `SN123`,
`Server`, `No iLO` is an asset, and `PDU 1` is no value. Any other row is a header row
when it has one of these:
- a label that is never a value (`Name`, `Make`, `Model`, our other headers), and one
  more label or a DATA, MGMT or IP name;
- nothing but labels and DATA, MGMT or IP titles. Labels that can be values too
  count here (`Host`, `Rack`, `RU`, `Serial`, `Server`, `Switch`, `Device`, `Port`,
  `Address`);
- two such cells, right below a blank row or a row of DATA, MGMT or IP titles;
- `Serial` or `RU`, and a DATA, MGMT or IP title (`Serial #`, `Asset`, `DATA 1`);
- an IP name with an address below it, when it says only IP (`IDRAC IP`) or a label
  is in the row too (`Host`, `Host IP`). Text that has an address in it is a value.

A row of DATA, MGMT or IP titles right above the header row goes with the second
table. The table's own header repeated is read as a blank row, and so is the row of
titles above it when that is repeated with it.
A file with either is a raw F-T, even in our template.

No rule gets every sheet right, so a person can say that the row we named belongs to
the list. When that row holds titles, the header row right under it is named too. Both
are then read as ordinary rows. The reading goes on from there, and stops again at the
next row that looks like a header.

**That table's DATA, MGMT and IP titles (call, added during the build).** Once a
person says that, the columns under such a title in the second table are held back,
whatever the list calls them. This is how the titles are found:

- We look in the rows we named and in the three filled rows above them. Of those
  three, a row with a cell that says exactly `DATA`, `MGMT` or `IP` always counts.
  The others count only below the last asset, which is a row with a value under a
  serial number heading of the list.
- A title reaches the same columns as in a first table (section 2), but only the ones
  this table uses, and none whose heading in it is one the importer accepts as ours.
- In the rows we named, a cell that is a DATA, MGMT or IP name always counts for its
  own column.

A column held back this way shows as Not saved, and a person can match it by hand. One
that was matched already keeps its match, with a line that names the row of the title.

In these layouts the switch and port columns of the second table still go up **(call,
accepted during the build)**. They show as Kept as extra, and Skip doesn't keep them
out: the person has to take them out of the file first.

- A title that isn't exactly `DATA`, `MGMT` or `IP` (`Data Ports`, `DATA 1`,
  `Management`), with a number such as `DC1` in the same row, right over the list's
  serial numbers.
- The same title with that number in a row below it, such as a row of switch names.
- A typed title that says more than `Data Ports` does (`Data connections to switch`),
  with a blank row under it.
- `DATA` more than three filled rows above the rows we named.
- `DATA` merged over every column of the second table. It reads as the sheet's own
  title, as it does over a first table.

### 4. The cleaned file

The uploaded file is built in the browser and has one sheet:

- one column per matched target, under our header;
- Serial Number, even when unmatched (blank), because the importer needs it;
- each kept extra column under the client's own header.

It has **no** columns for unmatched targets, so the importer can tell "not in the
file" from "blank" (section 6). An extra whose header the importer would
recognize (a skipped second `Owner`) gets ` (client)` added so it is not read as
ours **(call)**.

**`raw_ft` keeps the client's own column names (call).** The matches go up with the
file, so the importer writes each matched value under the client's header
(`Future Rack`, not `Destination Rack`). It is their row as sent, minus the
sensitive columns, and label templates that place a client column by name keep
working. The blank Serial Number column we add is not part of it.

Blank rows keep their place and the upload sends the client's header row number,
so the row numbers in Review are the client's own **(call)**. The number lives in
the job's options and carries through check, import, re-check and reprocess.

Convert Raw F-T builds its download the same way, so its file also carries the
extras and drops the sensitive columns.

### 5. Remembering the matches

- **Where:** a nullable `initiatives.ft_matches` JSONB:
  `{columns: {<key>: {header, target | null, stripped?}}, last_targets, sheet,
  header_row, saved_at, saved_by}`. `target: null` is Skip. Column names and choices only,
  never values. The key is the header as the match step shows it, lower-cased and
  including any ` (2)`, so `Rack` and `Rack #` stay apart. `last_targets` lists
  the targets the latest raw version filled.
- **One target, one column:** giving a target to a different column forgets the old
  column's match. Renaming `Future Rack` to `New Rack` in version 2 therefore
  asks once, and version 3 passes.
- **Columns spelled like ours** match themselves. They are saved only when a person
  chose something else, and Data and Mgmt always.
- **Not saved once, not saved again (call, added during the build).** A skipped
  column that was stripped is remembered as stripped (`stripped: true`). It stays
  out of every later version, even when its values or the title over it no longer
  look sensitive, until a person matches it. Skipped again after that, it is judged
  afresh. A version sent from Convert Raw F-T, which doesn't know what the move
  remembers, doesn't clear it either.
- **When saved:** with the upload that starts a check. The matches travel as a
  form field and are written in the same transaction as the job. Columns
  remembered earlier but absent from this version are kept.
- **Create a move in steps:** saved on the draft's payload, outside `assets`, so
  "Upload a different file" keeps them. `apply_job` copies them to the new move.
- **Convert Raw F-T:** on its own it has no move, so it remembers nothing.
  "Import into a move" hands the matches over with the file, and they are saved
  on that move.
- **Reading them:** a route for the move's matches, gated like the import. The
  draft already returns its payload.

**Reuse.** When a raw F-T is dropped on a move with saved matches:

- The remembered sheet and header row are used when they fit; otherwise both are
  detected as today. They fit when the row has a column for every target in
  `last_targets`, or at least half of the saved columns **(call, added during the
  build)**.
- When two or more sheets could be the list, such as an old tab kept beside the
  new one, the match step opens and says so, even when nothing else is new: only a
  person can say which one to import. A sheet could be the list when it fits, or
  when it has a column for Serial Number (for Asset Name, when the last version had
  no serial numbers) in the header row detected or remembered, since the new tab may
  have renamed columns **(call, added during the build)**.
- The match step is passed automatically, and the file goes to the check, when all
  of these hold: every column is remembered or spelled like ours, no two claim
  the same target, and every target in `last_targets` is still filled.
- **Otherwise** the match step opens. New columns come first, marked **New**, with
  a suggestion where there is one. If a target filled last time has no column, a
  line names it: "Future Rack was matched to Destination Rack last time and isn't
  in this file." Continuing accepts that, and the next version passes.
- A column with no header is only known by its position (`Column F`), which can
  shift. It is remembered when skipped; when it was matched, the match step opens
  each time.

The first raw F-T for a move always shows the match step.

### 6. What an updated F-T does to an asset already on the move

**Status.** The importer no longer writes `status` or `status_at` on a roster row
that already exists. The placement re-check that follows still moves rows
between Loaded, Location Collision and Orphan node, and never touches a row that
has progressed. New rows still start as Loaded. A scan taken before the import but
sent after it now counts, because nothing is reset.

**Verified.** `destination_verified` is cleared when a destination location field
changes. Otherwise an asset checked at its old rack would show as verified at the
new one, and count in the Move Dashboard's verified total. `source_verified` is
never cleared: an updated F-T changes where an asset is going (Jimmy).

**Values.**

| In the file | Result |
|---|---|
| Column matched, cell filled | the new value |
| Column matched, cell blank | cleared, as now |
| Column skipped or not in the file | left as it was |

`raw_ft` is replaced by the new row.

**The record.** Three new columns on `initiative_assets`:

| Column | Type | Meaning |
|---|---|---|
| `ft_updated_at` | timestamptz, null | when an updated F-T last changed this row; null until one does |
| `ft_location_changed` | boolean, not null, default false | whether that update changed the destination |
| `ft_changes` | jsonb, null | what that update changed, and the status the asset had then |

- `created_at` stays the "added" timestamp. `updated_at` cannot be used because
  scans and manual edits set it too.
- **What counts as a change:** a difference in wave, disposition, owner, cable
  info, vendor involved or any location field, comparing only columns in the
  file. A change only in the kept extras does not count **(call)**.
- **An RFID tag never counts:** we apply the tags, not the client (Jimmy). A file
  that carries a new tag still sets it on the asset, as now, and Review lists the
  row as an update with "RFID tag" in its message, but the three columns above are
  left alone.
- **`ft_location_changed` is calculated by the importer**, true when the
  destination pod, rack, RU or position changed. A person never sets it. A source
  change never sets it: source locations only change before an asset is verified
  or the move starts (Jimmy).
- **A source change is still applied and recorded** in `ft_updated_at` and
  `ft_changes` like any other field. The importer does not block one that arrives
  later than that **(call)**.
- **All three describe the same update, the latest one that changed the row
  (call).** If version 2 moves the rack and version 3 changes only the owner,
  the boolean goes back to false. A version that changes nothing on the row
  leaves all three alone.
- `ft_changes` is `{job_id, status, fields: {<field>: {from, to}}}`. For cable
  info it records only that it changed, not the values.
- `from` is the value before the import. A second write by the same job (a
  serial listed twice, or a job run again after its worker stopped) keeps the
  first `from`.
- A row with no change and no new tag is not touched, apart from `raw_ft`. Its
  `updated_at` stays, and so does the asset's own: today the importer sets that
  whenever the row has an RFID tag, even the same one. Asset watches read both.
- A row first added by this import is new, not updated.

### 7. Screens

**Import assets.** Four steps: Upload, Match, Review, Import. A file already in
our template passes Match automatically.

```
Upload  →  Match  →  Review  →  Import

Match columns
Their column      Sample values     Our column
Future Rack       (samples)         [Destination Rack ▾]   Suggested
Notes             (samples)         [Skip ▾]               Kept as extra
DATA 1            (samples)         [Skip ▾]               Not saved
IDRAC IP          (samples)         Stripped               Not saved
```

The markers are Suggested, Remembered, New, Kept as extra and Not saved. The
sheet and header row controls Convert Raw F-T has are available here.

With remembered matches, a line shows under the file and again in Review:
**Matched the same way as last time (date) · Change matches**, with the stripped
columns named. Change matches opens the match step with the same file.

**Create a move in steps.** The From-To step gains the same match step before its
check. Its "Step x of 5" count does not change.

**Review (both).** Rows are split into will update and **unchanged**, a new row
result with its own count. An updated row's message lists each change, such as
"Destination Rack: old → new". The downloadable report carries the same.

**The move's asset list.**
- An **FT updated** chip with the date, beside Status. It shows only when the
  asset was past Loaded at the time (not Loaded, Location Collision or Orphan
  node), read from the status in `ft_changes`. Hovering lists the changes.
- Two optional columns, sortable, filterable and in the CSV export: **FT
  Updated** (date) and **FT Location Changed** (Yes / No).
- No clear button. The next F-T that changes the asset moves the date.

**The asset's page on the move.** A From-To update block in Move Details with the
date, whether the destination changed, and each old and new value. Hidden until an
updated F-T changes the asset.

### Deploying it

Two slots that share one database: the import worker of the slot still on the old
version can take an import made in the new portal. It doesn't fail. It sets statuses
back to Loaded In System and empties the fields whose columns weren't in the file. So
update both slots one right after the other, and import no From-To list and create no
move in steps until the second one is done. If that one has to wait, stop its
`import-worker` first; `deploy/stack/README.md` has the command.

## Constraints

- The client's original file never leaves the browser.
- Whoever can open Create a move in steps must be able to load the template
  columns; that route asks for `initiatives:change` today and the wizard only
  needs `initiatives:add`.
- New nullable or defaulted columns only, so an older API slot keeps working
  during a deploy. The next free migration number is 0142.
- Existing users of the row results must handle `unchanged`: the crate estimate
  (counts like `updated`), the finished notice, the summary, the report page and
  the .xlsx report.
- These describe or assert the old status reset and must be updated: `worker.py`,
  `jobs.py`, `status_rules/recency.py`, `test_move_asset_import_commit.py`
  (`test_reimport_updates_and_resets_status`) and two tests in
  `test_status_rules_recency.py` (the re-uploaded list ones).
- Existing portal patterns: ComboBox, DataTable, chips, theme colors, buttons
  always visible without scrolling, American English, 24-hour times.

## Left to the builder

- How the match step is shared between the three pages.
- Route and form field names, and the exact shape of the shared test cases.
- Styling of the markers within the existing chip classes.

## Testing

- **Matching:** every rule in section 1, including "Future Rack" to the left of
  any current rack column, and `DATA1` without a space.
- **Sensitive columns:** shared cases for the browser and server. The built file
  and `raw_ft` contain no stripped header or value. The upload route refuses a
  raw file and stores nothing.
- **Remembering:** save and reuse on a move, through the wizard to the new move,
  and through Convert Raw F-T; a new column, a missing matched column, and a
  remembered Skip. A renamed column asks once, then the next version passes.
  Importing a file in our own template in between does not disturb the matches.
- **Updates:** a progressed asset keeps its status and `status_at`; skipped
  columns keep their values and matched blanks clear them; `ft_location_changed`
  is true for each destination field and false for a source-only or owner-only
  change; a new destination clears `destination_verified` and nothing clears
  `source_verified`; a new RFID tag alone sets none of the three columns; an
  unchanged row keeps both `updated_at` values; a re-run job keeps the first
  `from`.
- **Screens:** the chip shows only for assets that were past Loaded; Review shows
  old and new values; row numbers match the client's file.

## Found along the way, not included

"Vendor Involvement" counts any text as yes, so a client's "no" is saved as yes,
although our template says "yes or no".
