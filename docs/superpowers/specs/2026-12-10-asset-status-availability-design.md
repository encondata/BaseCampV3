# Asset status availability: Portal, Kiosk web, Kiosk app

Date: 2026-12-10
Status: draft, awaiting Jimmy's approval

## Intent

Today every status value has one switch, "Available in pickers"
(`status_values.is_active`), and every app obeys it the same way. For
asset statuses Jimmy wants that one switch replaced by three settings,
one for each place a person picks an asset status:

| Setting   | Covers                                                    |
|-----------|-----------------------------------------------------------|
| Portal    | every asset status picker in the portal                   |
| Kiosk web | the browser kiosk and the laptop edition                  |
| Kiosk app | the Android app (Zebra handhelds included) and the iOS app |

Each setting is **Yes**, **No** or **Developers only**. Developers only
means the status is offered only to people who hold the Developer role
(the same people who see Admin › Variables, the `devtools` resource). A
status can then be live on one surface, hidden on another, and offered
only to developers on a third, for example while a new kiosk scan type is
being tried out.

## Goals

- Three settings per asset status, stored together in one JSON column.
- Every asset status picker follows the setting for the place it runs,
  and the person signed in.
- Admin › Variables edits and shows the three settings.
- Nothing changes on the day this ships: existing statuses keep offering
  exactly what they offer now.

## Non-goals

- Other record types. They keep their "Available in pickers" checkbox.
  The JSON column exists on every status row, but only asset rows use it
  for now.
- Refusing a status. Availability only decides what pickers offer.
- Changing how move progress is computed.

## Anti-goals

- A status hidden from a surface stops working there. Jimmy's standing
  rule (2026-11-27): a status that isn't offered "should still be allowed
  to be used, it just isn't selectable from the GUI". A kiosk already set
  to a status, a scan that names it, a rule that sets it, and a record
  that sits on it all keep working and keep rendering with their label
  and color.
- A non-developer is offered a Developers-only status anywhere, including
  through a cached list on a shared laptop.
- The portal and a kiosk disagree on what that kiosk may be set to.

## Decisions (Jimmy's)

1. Settings: Portal, Kiosk web, Kiosk app; values Yes, No, Developers only.
2. "Developers only" means people with the Developer role.
3. The server decides (approach A below), the way "Available in pickers"
   works today.
4. The portal's per-kiosk scan type pickers follow **that kiosk's kind**:
   an Android kiosk's list follows Kiosk app, a laptop's follows Kiosk web.
   The developer check uses the portal user.
5. Edit dialog: three rows of the portal's segmented control replace the
   checkbox, for asset statuses only (sketch below).
6. Variables list: for asset rows the Active column shows the three
   settings instead of the Active/Inactive chip (sketch below).
7. The Portal setting covers only the pickers that change an asset's
   status. Portal screens that look at or react to statuses (filters,
   watches, the Status Rules editor, report columns) show every status
   offered to this person on any surface, so a kiosk-only checkpoint can
   still be filtered, watched and given rules in the portal.

## Approaches considered

**A. The server decides (chosen).** One server rule takes the surface
(portal, kiosk web, kiosk app) and whether the signed-in person is a
developer, and returns the statuses to offer. Portal pickers ask as the
portal; Settings › Devices asks as the kind of kiosk being edited; each
kiosk says what it is when it loads its setup options. This is the same
shape as today, where `active_statuses()` and `_active_scan_types()`
filter on the server and the clients show what they are given. The rule
lives and is tested in one place; each kiosk codebase gains a one-line
change to say what it is, and an older build that doesn't say still gets
a safe list (see "Kiosks that don't say what they are").

**B. Every app decides.** The server sends the three settings and a
"you're a developer" flag; the portal, web kiosk, Android and iOS each
filter. Rejected: the rule is written four times in three languages, and
installed phones keep offering everything until they update.

**Dropped early:** a separate status list per surface. It copies the
whole vocabulary three times to change what's visible.

## Design

### Data

- New migration (next number after `0133_app_distribution`): add
  `status_values.availability JSONB NULL`.
- Shape, asset rows only:
  `{"portal": "yes"|"no"|"dev", "kiosk_web": "yes"|"no"|"dev", "kiosk_app": "yes"|"no"|"dev"}`.
  All three keys are always present on an asset row. Non-asset rows keep
  `NULL`.
- Backfill: an active asset status gets `yes` on all three, an inactive
  one `no` on all three.
- An asset row whose `availability` is still `NULL` (a row written by
  code or a seed rather than through the API) is read as `yes` on all
  three when `is_active` is true and `no` on all three when it is false.
  (My call: seeds and tests that build status rows keep working.)
- `is_active` stays as a column and, for asset rows, is kept in step by
  the server: it is true when any of the three settings is not `no`.
  Everything that reads `is_active` today and is not a picker keeps
  working unchanged: progress bars, the Variables page's Active filter,
  usage counts, the move load test's readiness check.

### The server rule

One helper, for example `status/availability.py`:

```
pickable_asset_statuses(db, surface, is_developer) -> list[StatusValue]
```

- `surface` is `portal`, `kiosk_web`, `kiosk_app`, or `any` (decision 7).
- A status is offered when its setting for that surface is `yes`, or `dev`
  and the person is a developer. With `any`, it is offered when that holds
  for at least one of the three surfaces.
- Order is the picker order used today: `sort_order`, then natural label.
- `is_developer` is `"developer" in actor.roles` (the same test the access
  resolver uses for `developer_only` resources). Wherever no person is
  behind the request, it is false.

### Who asks for what

| Where                                                             | Surface                        | Developer check   |
|-------------------------------------------------------------------|--------------------------------|-------------------|
| Portal asset status pickers (`GET /status-values?record_type=asset&surface=portal`) | portal | the portal user |
| Settings › Devices scan type (`allowed_scan_types`, device detail `options`, `PATCH /devices/{id}/scan-type`) | the device's kind | the portal user |
| Scanning Hardware device create/edit modal (`DeviceEditModal`)    | the kind chosen in the form    | the portal user   |
| `/kiosk/setup-options` `scan_types` (web kiosk, laptop, Android, iOS: Kiosk Setup and the Scan type pickers) | what the kiosk says it is | the person signed in on the kiosk |
| Bulk Actions › Update assets status choices (`assets/bulk_update.py`) | portal                     | the person applying the job |
| Status filters: Assets list, Initiative Detail (`surface=any`)    | any                            | the portal user   |
| Asset watch "Status becomes X" picker and its server check (`notifications/asset_watches.py` `_check`) | any | the watcher |
| Status Rules editor (`GET /status-rules/schema` `trigger_statuses`, `api/routes/status_rules.py`) | any | the portal user |
| Move Scan History report columns (`reports/move_scan_history/gather.py:197`) | any (plus any status with counts, as today) | the person running the report |

Device kind to surface (my call, from the `devices.sub_type` values we
store): `web`, `laptop`, `pi` → Kiosk web; `android`, `zebra`, `ios` →
Kiosk app.

A device with no `sub_type` is treated like a kiosk that didn't say what
it is (see below): only statuses offered on both kiosk surfaces.

`allowed_scan_types` keeps its station rules on top (Label Station:
Labeled only; RFID and Dock Stations: labels containing "RFID"). It gains
the developer flag as an argument, so the device detail and the scan-type
PATCH both use the portal user.

It also gains the browser kiosk's own rule, which today lives only on the
kiosk (`kiosk/src/lib/scanTypePicker.ts`, `webScanTypes`): a browser kiosk
hides scan types whose label contains "RFID" and the `active` status. The
laptop edition doesn't apply it. Without this, Settings › Devices can
already put a browser kiosk on a scan type its own picker never offers,
which decision 4 rules out. (My call, following decision 4. The builder
matches whatever the kiosk bundle does for `pi`.)

The per-kiosk Checkpoints card (Settings › Checkpoints,
`portal/src/components/hardware/kiosk/CheckpointsCard.tsx`) is a per-kiosk
scan type picker too, so it follows that kiosk's kind and drops its own
`is_active` filter.

`GET /status-values?record_type=asset` **without** `surface` keeps
today's meaning (the active list) so Home, Move Dashboard and Initiative
Detail progress keep their weights. Initiative Detail uses one list for
both progress and its status filter; the filter moves to the `any`
list (decision 7) and progress stays on the unfiltered one.

### Kiosks that don't say what they are

`/kiosk/setup-options` takes a new query parameter,
`surface=kiosk_web|kiosk_app` (the same word the portal's
`GET /status-values` uses; `kind` is already taken by
`/kiosk/labels/vocab`). The web kiosk (and so the laptop, which serves the
same bundle) sends `kiosk_web`; Android and iOS send `kiosk_app`. A request without it, from a build
made before this change, gets only statuses offered on **both** kiosk
surfaces for that person. With the backfilled values (all yes or all no)
that is exactly today's list, and it never offers more than either kiosk
kind allows.

### The laptop edge cache (constraint)

The laptop edition's edge keeps one cached copy of `/kiosk/setup-options`
(`kiosk_laptop/edge/src/edge/sync.py`, `sync_paths`) and shares its cache
across every person signed in on that laptop. Once the list depends on
who asks, a developer's list must never be served to a non-developer from
that cache, online or offline. The edge must also request `surface=kiosk_web` in
its own sync. How (cache per developer flag, or don't cache a list that
contains Developers-only statuses) is left to the builder; the outcome
must be tested.

### API for editing

- `StatusValueOut` gains `availability` (null for non-asset rows).
- `POST /status-values` and `PATCH /status-values/{record_type}/{key}`
  accept `availability` for asset rows. The server validates exactly the
  three keys and the three values (422 `invalid_availability`) and sets
  `is_active` from it.
- A new asset status with no `availability` given starts as yes on all
  three, as creating one does today.
- For an asset row, `is_active` is no longer accepted in a PATCH (422
  `use_availability`), so the two can't disagree. For any other record
  type, sending `availability` is 422 `availability_not_supported`.
  (My calls; the error codes are the builder's to name.)
- The change goes in the audit log like any other status edit.

### Admin › Variables

Edit dialog, asset statuses only, in place of the checkbox. Uses the
portal's existing segmented control. The "N records use this value" note
stays:

```
Available in
  Portal      [ Yes | No | Developers only ]
  Kiosk web   [ Yes | No | Developers only ]
  Kiosk app   [ Yes | No | Developers only ]
  12 records use this value. They keep their label and color.
```

Variables list, asset rows: the Active column shows the three settings,
for example `Portal ✓ · Web Dev · App ✕`, instead of the Active/Inactive
chip. Other record types keep the chip. The Active filter keeps working
off `is_active`. The CSV export gains the three settings (my call).

### Portal pickers that change

Callers of `listAssetStatuses()` that change an asset's status ask with
`surface=portal`: the asset edit dialog and the bulk row editor
(`AssetBulkRowDetails`, which drops its own `is_active` filter). Callers
that look at or react to statuses ask with `surface=any`: the watch
dialog, the Assets list status filter and Initiative Detail's status
filter. Home and Move Dashboard keep the unfiltered list for progress.
Asset Detail's use isn't settled here: if it feeds an edit it's
`portal`, if it feeds a filter or display it's `any`. The builder should
confirm each caller's use when editing it.

`DeviceEditModal` stops filtering the full developer-only listing on the
client and asks for the surface that matches the form's device kind.

The asset edit dialog is also opened from Initiative Detail, Move Asset
Detail and Warehouse; those follow Portal too.

Every picker keeps showing the record's current value even when that
value isn't offered to this person, as the asset edit dialog already does
for an inactive status, with the existing "Not in the active list" note.
Saving a record unchanged never fails because its status isn't offered.

Bulk Actions › Update assets: a row whose status is unchanged is always
accepted, so an export re-uploaded as-is never comes back needing
attention. A changed status must be offered on Portal to the person who
applies the job. (My calls.)

The move load test's e2e helper PATCHes `is_active` on asset statuses.
It moves to `availability` with this change, since the new 422 would
break it.

## Testing (what must be proven)

- The rule: every surface (including `any`) × yes/no/dev ×
  developer/non-developer.
- A status that is Portal: No and Kiosk app: Yes still appears in the
  Assets filter, the watch dialog and the Status Rules editor, and a
  watch on it is accepted.
- The browser kiosk rule: Settings › Devices never offers a `web` kiosk
  an RFID scan type or `active`.
- Backfill: active → yes/yes/yes, inactive → no/no/no, `is_active` kept in step.
- `/kiosk/setup-options` with `surface=kiosk_web`, `surface=kiosk_app` and none.
- Settings › Devices: options and PATCH follow the device's kind and the
  portal user's role.
- A kiosk set to a status that is later set to No keeps scanning as it.
- The edge cache never hands a developer's list to a non-developer.
- Portal: dialog round-trip, list column, pickers hide No and show
  Developers only to developers.

## Left to the builder

- Names: the helper and error codes.
- How the edge cache meets the constraint above.
- Plumbing `surface` into the web kiosk, laptop, Android and iOS calls
  (Android `OkHttpKioskApi`, iOS `URLSessionKioskApi`, web `kiosk/src/lib/api.ts`).
- Visual details of the list cell, within the existing chip styles.

## Follow-ups (not in this change)

- Trackers: after merge, the parity sheet and Harbor Master get the usual
  note if this maps to a row or card.
