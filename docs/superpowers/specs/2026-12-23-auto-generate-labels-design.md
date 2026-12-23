# Auto generate labels on location update

Date: 2026-12-23. Requested by Jimmy, who asked for it to be built without a
question round. Calls marked **(our call)** were made for him and are listed in
the hand-over so he can change them.

## What he asked for

- System settings gets a new **Labels** tab.
- The tab has one on/off switch: **Auto generate labels on location update**.
- When an asset's source or destination location is updated on an initiative,
  the switch decides: on = generate a new label for that asset, off = do nothing.
- Added by Jimmy while it was being built: this should cover card **SS-481**
  (generate labels automatically when a rack position is set) and, if it fits,
  **SS-553** (label generation writes one label at a time).

SS-481 describes V2's Label Generator service (`helper_scripts/label_generator.py`):
every 2 seconds it gave each asset on a move that had no label a Top and a Front
label, new rows included. So an asset's **first** label counts here too, not only
a replacement.

## Why

A label prints where the asset comes from or goes to. After a location edit the
label already generated is wrong, and today someone has to open Generate Labels
and run the whole initiative again to replace it.

## How it works today

- `generated_labels` keeps one label per asset, initiative, label type and DPI.
  `labels/generate/staleness.py` works out that a label no longer matches its
  asset when labels are read.
- A run (`label_generation_runs`) covers the whole initiative, one at a time,
  and is processed by the `label-worker` process.
- An asset's source and destination live on its initiative row
  (`initiative_assets`): pod, rack, RU and position for each side. Two places
  write them on a row that already exists: `PATCH /initiatives/assets/{id}` and
  the Move Assets import (`imports/move_assets.py`).

## Behavior

1. The switch is stored in `system_config`, section `labels`, key
   `auto_generate_on_location_update`. It is off until someone turns it on, so
   nothing changes on upgrade **(our call)**. Viewing needs `settings:view`,
   changing `settings:change`; changes are audited, like the other tabs.
2. A location update is a change of value in any of `source_pod`,
   `source_rack`, `source_ru`, `source_position`, `destination_pod`,
   `destination_rack`, `destination_ru`, `destination_position` on an asset
   already on the initiative, or an asset added to an initiative with any of them
   filled in (an import). Saving the same value again is not an update. Turning
   the switch on does not go back over assets that are already there **(our
   call)**.
3. With the switch on, the edit adds the asset to a small queue in the same
   transaction as the edit. With it off, nothing is queued. Turning the switch
   off also drops the location changes still waiting **(our call)**. The edit
   never waits for a label, and never fails because of one.
4. `label-worker` empties the queue between runs, normally within a few seconds.
   For the asset it generates every label type and DPI that initiative already
   has asset labels for **(our call)**. On an initiative with no asset labels yet
   it generates Top and Front, V2's pair, at 300 DPI, the Generate Labels default
   **(our call)**; of the two, one that is switched off or has no template is left
   out. An asset whose location is empty and that has no label gets none.
5. It uses the template the asset's current label was made from, so a template
   picked by hand on Generate Labels is kept. An asset without a label of that
   type and DPI uses the template of the initiative's newest one. If that
   template is off or can no longer print at that DPI, the normal automatic
   choice is used; if there is none, the old label stays and a warning is logged.
6. A label whose printed text did not change is left alone (an asset moved and
   moved back, or a label that prints only the side that was not edited).
7. While a run is processing an initiative, its queued assets wait for the run to
   finish, so an older value can never overwrite the newer label.
8. If a refresh fails, the old label stays and reads as out of date, as today.

Container labels are not affected: they do not print an asset's location.

## SS-553: writing labels in batches

`runner.py` writes each label in its own savepoint and statement, about three
trips to the database per label. It will write one batch (200 labels) with one
statement. Only when that statement fails does it write that batch label by
label, each in a savepoint, so one bad label still costs only itself. Counts,
error rows, skip rules, cancel and heartbeat stay as they are, and the refresh
above uses the same writer. Done when a run's labels are the same as before and
it takes a fraction of the database trips.

## Not included

No new list, badge, notification or history entry, no automatic printing, and no
change to the kiosk apps.

## Approaches considered

- **A small queue the label worker empties (chosen).** The edit stays fast, a
  1,000-row import works the same as one edit, and Generate Labels stays free.
- **Queue a normal run per edit.** Reuses everything, but blocks the Generate
  button ("a run is already active"), fills Recent runs with one-asset runs, and
  regenerates other out-of-date labels nobody asked about.
- **Generate inside the request.** No queue, but large imports get slow and a
  template problem could fail the edit.
