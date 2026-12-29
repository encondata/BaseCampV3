"""Move-assets import pipeline (V2 upload-ft parity on the V3 schema).

Pure of HTTP and job-queue concerns: callers hand in parsed rows and
options and get back the report dict that lands in import_jobs.results.
Contains the complete pipeline: row helpers, the shared validate/commit
pipeline (run_import), and the post-commit placement re-check
(serversherpa.racks.recheck).
"""

import logging
import secrets
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.assets.bulk_update import RFID_LENGTH, normalize_rfid
from serversherpa.assets.bulk_update import _rfid_key as rfid_key
from serversherpa.assets.model_index import (
    build_model_index,
    display_name,
    normalize_model_key,
)
from serversherpa.clientgroups.service import rematch_rows
from serversherpa.db.models import Asset, AssetModel, Client, Initiative, InitiativeAsset
from serversherpa.imports import ft_record
from serversherpa.imports.parsing import CANONICAL, client_row, parse_upload, present_fields
from serversherpa.labels.generate.refresh import location_of, queue_location_refresh
from serversherpa.racks.recheck import recheck_placement

logger = logging.getLogger(__name__)

PRIORITY_MAX = 30
BATCH_SIZE = 500

ProgressFn = Callable[[int, int, int, int], Awaitable[None]]
CancelledFn = Callable[[], Awaitable[bool]]


def resolve_make_model_for_creation(asset_make: str,
                                    asset_model: str) -> tuple[str, str]:
    """(make, model) to insert into asset_models — ported from V2's
    upload_helpers: single-populated field splits on first space, then a
    duplicated make prefix is stripped from the model (at most twice) so
    Make='Dell' + Model='Dell R640' stores model='R640'. Model exactly
    equal to make is left alone."""
    make = (asset_make or "").strip()
    model = (asset_model or "").strip()
    if not make and model:
        parts = model.split(" ", 1)
        make = parts[0]
        model = parts[1] if len(parts) > 1 else parts[0]
    elif make and not model:
        parts = make.split(" ", 1)
        make = parts[0]
        model = parts[1] if len(parts) > 1 else ""
    for _ in range(2):
        if make and model.lower().startswith(make.lower() + " "):
            model = model[len(make) + 1:].strip()
    return make, model


GENERATED_SERIAL_PREFIX = "gnrtd-"


def new_generated_serial() -> str:
    """gnrtd- + 6 random lowercase hex characters (16.7 million values)."""
    return GENERATED_SERIAL_PREFIX + secrets.token_hex(3)


def _float(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def parse_row(n: int, canonical: dict, raw: dict, *,
              generate_serials: bool,
              present: frozenset[str] | None = None) -> dict:
    """One spreadsheet row -> typed import row, or an error entry.

    present names the canonical fields the file has a column for
    (parsing.present_fields); None means every one of them."""
    serial = canonical["serial_number"].strip()
    name_raw = canonical["asset_name"].strip()
    serial_generated = False
    if not serial:
        if not generate_serials:
            return {"row": n, "serial_number": "", "status": "error",
                    "message": "Missing required field: Serial Number"}
        serial_generated = True     # assigned by assign_generated_serials
    serial = serial.lower()

    make = canonical["asset_make"].strip()
    model = canonical["asset_model"].strip()
    make_model_str = (f"{make} {model}" if make and model
                      else model or make or None)

    cable_info: dict = {}
    for i in range(1, 7):
        if value := canonical[f"data_{i}"].strip():
            cable_info[f"data_{i}"] = value
    for i in range(1, 3):
        if value := canonical[f"mgmt_{i}"].strip():
            cable_info[f"mgmt_{i}"] = value

    notes: list[str] = []
    priority = canonical["priority"].strip() or None
    if priority and len(priority) > PRIORITY_MAX:
        notes.append(f"Priority truncated to {PRIORITY_MAX} characters")
        priority = priority[:PRIORITY_MAX]

    # Stored as the kiosk stores it (whitespace out, upper-cased, zero-padded
    # to 24) so a reader's full EPC matches it exactly.
    rfid_raw = canonical["rfid_tag"].strip()
    rfid_tag = normalize_rfid(rfid_raw) if rfid_raw else None
    if rfid_raw and rfid_tag is None:
        notes.append(f"RFID tag '{rfid_raw}' skipped: not a valid tag "
                     f"(letters and numbers only, at most {RFID_LENGTH} characters)")

    def _ru(field: str) -> float | None:
        text = canonical[field].strip()
        return _float(text) if text else None

    return {
        "row": n, "status": "ok",
        "serial_number": serial,
        "asset_name": (name_raw or serial).lower(),
        "asset_make": make, "asset_model": model,
        "make_model_str": make_model_str,
        "serial_generated": serial_generated,
        "rfid_tag": rfid_tag or "",
        "priority_wave": priority,
        "disposition": canonical["disposition"].strip() or None,
        "owner": canonical["owner"].strip() or None,
        "source_pod": canonical["source_pod"].strip() or None,
        "destination_pod": canonical["destination_pod"].strip() or None,
        "source_rack": canonical["source_rack"].strip() or None,
        "source_ru": _ru("source_ru"),
        "source_position": canonical["source_position"].strip() or None,
        "destination_rack": canonical["destination_rack"].strip() or None,
        "destination_ru": _ru("destination_ru"),
        "destination_position":
            canonical["destination_position"].strip() or None,
        "vendor_involved": bool(canonical["vendor_involvement"].strip()),
        "cable_info": cable_info,
        "raw_ft": raw,
        "present": frozenset(CANONICAL) if present is None else present,
        "notes": notes,
    }


def rows_from_file(filename: str, content: bytes,
                   options: dict | None) -> list[dict]:
    """The stored From-To file as typed rows, read with its job's options:
    header_row and ft_names (both absent for a file already in our template)
    keep the client's row numbers and column names. Raises ImportFileError
    when the whole file is unreadable."""
    opts = options or {}
    numbered = parse_upload(filename, content,
                            header_row=int(opts.get("header_row") or 1))
    names = opts.get("ft_names")
    generate = bool(opts.get("generate_serials"))
    return [parse_row(n, canonical, client_row(raw, names) if names else raw,
                      generate_serials=generate, present=present_fields(raw))
            for n, canonical, raw in numbered]


class _SimAsset:
    """Stand-in for an Asset in validate mode, which writes to these instead:
    a copy of one that exists, or one the import would create (no id). A later
    row with the same serial then meets what this one would have left."""

    def __init__(self, serial: str, *, id: uuid.UUID | None = None,
                 rfid_tag: str | None = None, pod_number: str | None = None,
                 model_id: uuid.UUID | None = None,
                 client_id: uuid.UUID | None = None) -> None:
        self.id = id
        self.serial_number = serial
        self.rfid_tag = rfid_tag
        self.pod_number = pod_number
        self.model_id = model_id
        self.client_id = client_id

    @classmethod
    def of(cls, asset: Asset) -> "_SimAsset":
        return cls(asset.serial_number or "", id=asset.id, rfid_tag=asset.rfid_tag,
                   pod_number=asset.pod_number, model_id=asset.model_id,
                   client_id=asset.client_id)


class _SimRosterRow:
    """The same for a roster row: the values an F-T can change, copied from
    the row if there is one, else as a new row starts."""

    def __init__(self, assoc: InitiativeAsset | None = None) -> None:
        for column in ft_record.TRACKED:
            setattr(self, column, getattr(assoc, column) if assoc is not None else None)
        if assoc is None:
            self.vendor_involved = False


async def _lookups(db: AsyncSession, initiative_id: uuid.UUID,
                   rows: list[dict]) -> tuple[dict, dict, dict, dict, dict]:
    """Batch lookups for the whole file: assets by serial, RFID holders,
    make/model literal + normalized (exact + alias fuzzy), current roster
    rows by serial."""
    serials = list({r["serial_number"] for r in rows})
    assets: dict[str, Asset] = {}
    if serials:
        for a in await db.scalars(
                select(Asset).where(Asset.serial_number.in_(serials))):
            assets[(a.serial_number or "").lower()] = a

    # One physical tag whatever its stored padding: other paths have saved
    # tags unpadded, so holders are found by the zero-stripped key.
    keys = list({rfid_key(r["rfid_tag"]) for r in rows if r["rfid_tag"]})
    rfid: dict[str, Asset] = {}
    if keys:
        for a in await db.scalars(select(Asset).where(
                func.upper(func.ltrim(Asset.rfid_tag, "0")).in_(keys))):
            rfid[rfid_key(a.rfid_tag or "")] = a

    # Matching is two-tier (see assets/model_index.py): a verbatim catalog
    # name or alias in `literal` always matches; the normalized map has had
    # every ambiguous key dropped, so a row that only reaches such a key
    # falls through to the review / force path. Each entry is
    # (model, method, display) where method is "exact" when the key came
    # from the catalog display name and "fuzzy" when it came from an alias
    # (a display name always wins over an alias spelled the same).
    index = await build_model_index(db)
    literal: dict[str, tuple] = {}
    for key, m in index.literal.items():
        display = display_name(m)
        literal[key] = (m, "exact" if key == display.lower() else "fuzzy", display)
    models: dict[str, tuple] = {}
    for key, m in index.normalized.items():
        display = display_name(m)
        method = "exact" if normalize_model_key(display) == key else "fuzzy"
        models[key] = (m, method, display)
    if index.ambiguous:
        logger.warning(
            "move-assets import: %d ambiguous make/model key(s) skipped, "
            "rows using them go to review: %s",
            len(index.ambiguous), ", ".join(sorted(index.ambiguous)))

    roster: dict[str, object] = {}
    ids = [a.id for a in assets.values()]
    if ids:
        by_id = {a.id: s for s, a in assets.items()}
        for assoc in await db.scalars(select(InitiativeAsset).where(
                InitiativeAsset.initiative_id == initiative_id,
                InitiativeAsset.asset_id.in_(ids))):
            roster[by_id[assoc.asset_id]] = assoc
    return assets, rfid, literal, models, roster


async def assign_generated_serials(
    db: AsyncSession, rows: list[dict], *,
    initiative_id: uuid.UUID | None = None,
    reuse_by_name: bool = True,
    stored: dict[str, str] | None = None,
    draw: Callable[[], str] = new_generated_serial,
) -> None:
    """Give every ok row flagged serial_generated (and still blank) a serial
    unique among the file's serials and every assets.serial_number
    (archived included). One batched lookup per round; collisions redraw.

    With initiative_id (and reuse_by_name), a pending row first tries to reuse the serial of the
    move's roster asset that has the same (case-insensitive) name and a
    gnrtd- serial, so re-uploading a sheet updates instead of duplicating.
    Reuse needs exactly one such roster asset, no other pending row with
    that name, and a serial no other row in the file already carries.

    stored ({str(row number): serial}) is what an earlier, interrupted run of
    the same job settled on; a row listed there takes that serial and nothing
    else, so it finds the asset the first run may have made for it."""
    for r in rows:
        if (stored and r["status"] == "ok" and r.get("serial_generated")
                and not r["serial_number"] and str(r["row"]) in stored):
            r["serial_number"] = stored[str(r["row"])]
            r["asset_name"] = r["asset_name"] or r["serial_number"]
    pending = [r for r in rows
               if r["status"] == "ok" and r.get("serial_generated")
               and not r["serial_number"]]
    if not pending:
        return
    taken = {r["serial_number"].lower() for r in rows
             if r["status"] == "ok" and r["serial_number"]}
    if initiative_id is not None and reuse_by_name:
        by_name: dict[str, list[str]] = {}
        for name, serial in await db.execute(
                select(Asset.name, Asset.serial_number)
                .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id)
                .where(InitiativeAsset.initiative_id == initiative_id,
                       Asset.serial_number.ilike(f"{GENERATED_SERIAL_PREFIX}%"))):
            if name:
                by_name.setdefault(name.lower(), []).append(serial.lower())
        pending_names = Counter(r["asset_name"] for r in pending
                                if r["asset_name"])
        still_pending = []
        for r in pending:
            name = r["asset_name"]
            owners = by_name.get(name, []) if name else []
            if (name and len(owners) == 1 and pending_names[name] == 1
                    and owners[0] not in taken):
                serial = owners[0]
                taken.add(serial)
                r["serial_number"] = serial
                r["serial_generated"] = False
                r["notes"].append(f"Serial {serial} reused from the existing "
                                  "asset with the same name")
            else:
                still_pending.append(r)
        pending = still_pending
    while pending:
        candidates: dict[str, dict] = {}
        for r in pending:
            s = draw().lower()
            while s in taken or s in candidates:
                s = draw().lower()
            candidates[s] = r
        existing = {(v or "").lower() for v in await db.scalars(
            select(Asset.serial_number).where(
                Asset.serial_number.in_(list(candidates))))}
        pending = []
        for s, r in candidates.items():
            taken.add(s)
            if s in existing:
                pending.append(r)
                continue
            r["serial_number"] = s
            if not r["asset_name"]:
                r["asset_name"] = s


async def run_import(
    db: AsyncSession, *,
    initiative_id: uuid.UUID,
    added_by: uuid.UUID | None,
    rows: list[dict],
    make_model_mode: str = "fuzzy",
    write: bool,
    source_label: str = "",
    progress: ProgressFn | None = None,
    is_cancelled: CancelledFn | None = None,
    commit: bool = True,
    progress_every: int | None = None,
    reuse_by_name: bool = True,
    client_choices: dict[str, dict] | None = None,
    client_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
    audit_actor: uuid.UUID | None = None,
) -> dict:
    """The shared pipeline. write=False (validate) runs the identical
    decision path with every DB write suppressed — assets, models and roster
    rows are simulated in-memory so later rows in the same file resolve, and
    are reported, exactly as they will be at commit. write=True commits in
    BATCH_SIZE batches (progress + cancel checks ride the batch boundary),
    then flags destination collisions and writes ONE audit summary row.

    An asset already on the move (SS-507): only the columns that are in the
    file are compared and written, a blank cell clearing its column, and its
    status is never written. What changed is told in the row's message and
    recorded on the roster row (ft_record.py; job_id says whose record it is).
    A new RFID tag, or the move's client set on the asset, makes the row
    `updated` too, but is not part of that record: it is ours, not the client's
    change. A row with nothing to change is `unchanged`; only its raw_ft is
    replaced.

    commit=False leaves every commit to the caller (the move-setup worker
    runs the whole create in one transaction); progress still fires at each
    boundary. progress_every overrides BATCH_SIZE as that boundary.

    reuse_by_name=False stops blank-serial rows from reusing a roster
    asset's gnrtd- serial (a review-rows reprocess passes only a subset of
    the file, so a name that was ambiguous in the whole file looks unique).

    Client of record (SS-526/527): client_id is the move's client, read from
    the initiative when not passed (a wizard check has no initiative yet and
    passes its draft's client). New assets, and existing ones with no client,
    get it. An existing asset (archived or not) that belongs to another client
    is a conflict: validate reports it as `conflict`; commit applies
    client_choices ({serial_lower: {"choice", "from_client_id"}}, see
    client_choices.py) — continue moves the asset to this client (audited,
    job_id in the changes) and imports the row as usual, but only while the
    asset still belongs to from_client_id; skip, no choice, or an owner that
    changed since the check leaves the row out as `skipped` (naming the
    current owner) with nothing written. A move without a client behaves
    exactly as before.

    audit_actor is who the audit rows name (the reassignments and the
    asset_import summary); it defaults to added_by. The worker passes the
    job's committer, while added_by stays the uploader on roster rows and
    created assets."""
    from serversherpa.imports.client_choices import choice_of
    from serversherpa.imports.owner_check import unmatched_owner_count
    from serversherpa.services.audit import audit, diff, snapshot

    if client_id is None and initiative_id is not None:
        client_id = await db.scalar(
            select(Initiative.client_id).where(Initiative.id == initiative_id))
    choices = {str(k).lower(): choice_of(v) for k, v in (client_choices or {}).items()}
    actor = audit_actor if audit_actor is not None else added_by

    await assign_generated_serials(db, rows, initiative_id=initiative_id,
                                   reuse_by_name=reuse_by_name)
    ok_rows = [r for r in rows if r["status"] == "ok"]
    assets, rfid_map, literal_map, model_map, roster = await _lookups(
        db, initiative_id, ok_rows)
    already_on_move = frozenset(roster)     # serials; `roster` gains this run's rows
    if not write:
        # what follows writes to these copies, never to the real rows
        assets = {serial: _SimAsset.of(a) for serial, a in assets.items()}
        roster = {serial: _SimRosterRow(assoc) for serial, assoc in roster.items()}
    force = make_model_mode in ("force", "hybrid")

    client_names: dict[uuid.UUID, str] = {}
    if client_id is not None:
        wanted = {a.client_id for a in assets.values() if a.client_id} | {client_id}
        client_names = {cid: name for cid, name in await db.execute(
            select(Client.id, Client.name).where(Client.id.in_(wanted)))}

    def _client_ref(cid: uuid.UUID) -> dict:
        return {"id": str(cid), "name": client_names.get(cid, "")}

    details: list[dict] = []
    created = updated = unchanged = review = errors = processed = 0
    conflicts = moved = skipped = 0
    created_models: list[str] = []
    cancelled = False
    # Per-run cache for matches found through the RESOLVED display name
    # (see below) — never written into `model_map`, which is the
    # ambiguity-guarded normalized map `_lookups` built. `mm_key` here may
    # be a key `_lookups` deliberately dropped as ambiguous; writing a
    # literal-tier result back into `model_map` under it would re-open that
    # guard for a later row whose string normalizes to the same key but
    # matches nothing literally.
    resolved_cache: dict[str, tuple] = {}

    touched: list = []      # roster rows written this batch (Owner re-match)
    relocated: list[uuid.UUID] = []          # their assets whose location changed (new labels)
    imported_owners: list[str | None] = []   # Owner of each row that imported
    ft_before: dict[str, tuple] = {}         # serial -> its F-T record before this job

    def _write_roster_row(assoc: InitiativeAsset | _SimRosterRow, r: dict, changes: dict,
                          now: datetime) -> None:
        location = location_of(assoc)        # all empty on a new row
        for column, (_, value) in changes.items():
            setattr(assoc, column, value)
        if not write:
            return
        assoc.raw_ft = r["raw_ft"]
        touched.append(assoc)
        if not changes:
            return
        assoc.updated_at = now
        if location_of(assoc) != location:
            relocated.append(assoc.asset_id)
        if not changes.keys().isdisjoint(ft_record.DESTINATION_FIELDS):
            assoc.destination_verified = None       # it was checked at the old place
        serial = r["serial_number"]
        if serial in already_on_move:
            before = ft_before.setdefault(serial, ft_record.before_job(assoc, job_id))
            ft_record.record(assoc, changes, job_id=job_id, now=now, before=before)

    async def _one_row(r: dict) -> None:
        nonlocal created, updated, unchanged, review, errors, conflicts, moved, skipped
        if r["status"] == "error":
            errors += 1
            details.append({"row": r["row"],
                            "serial_number": r["serial_number"],
                            "status": "error", "message": r["message"]})
            return

        serial = r["serial_number"]
        notes = list(r["notes"])
        now = datetime.now(UTC)              # this row's own time, not the run's

        # RFID skip-and-flag: a tag held by a DIFFERENT asset (DB or an
        # earlier row of this file) is not written; the row still imports.
        rfid_to_write = r["rfid_tag"] or None
        if rfid_to_write:
            holder = rfid_map.get(rfid_key(rfid_to_write))
            if holder is not None and \
                    (holder.serial_number or "").lower() != serial:
                shown = rfid_to_write.lstrip("0") or "0"   # as the portal shows it
                notes.append(
                    f"RFID tag '{shown}' skipped: already assigned "
                    f"to serial '{holder.serial_number}'")
                rfid_to_write = None

        asset = assets.get(serial)
        moved_from = client_note = None
        if (client_id is not None and asset is not None
                and asset.client_id is not None and asset.client_id != client_id):
            # The serial belongs to another client: the same physical device.
            current = _client_ref(asset.client_id)
            choice, from_client = choices.get(serial, (None, None))
            # a Continue holds only for the owner the check saw
            go = (choice == "continue" and from_client is not None
                  and from_client == str(asset.client_id))
            if not write or not go:
                if write:
                    skipped += 1
                    status = "skipped"
                    message = f"Skipped — belongs to {current['name']}"
                else:
                    conflicts += 1
                    status = "conflict"
                    message = f"Belongs to {current['name']}"
                    # held as a processed row's tag would be, so a later row
                    # with the same tag reads the same at check and commit
                    if rfid_to_write:
                        rfid_map[rfid_key(rfid_to_write)] = asset
                details.append({
                    "row": r["row"], "serial_number": serial, "status": status,
                    "message": message,
                    "asset_id": str(asset.id) if getattr(asset, "id", None) else None,
                    "serial_generated": r["serial_generated"],
                    "current_client": current,
                    # the crate estimate counts a row that may come along
                    "model_id": str(asset.model_id) if getattr(asset, "model_id", None)
                    else None})
                return
            before = snapshot(asset, ["client_id"])
            asset.client_id = client_id
            asset.updated_at = now
            audit(db, actor_id=actor, entity_type="asset", entity_id=str(asset.id),
                  action="update",
                  changes={**diff(before, snapshot(asset, ["client_id"])),
                           "source": {"from": None, "to": "from_to_import"},
                           "job_id": str(job_id) if job_id else None})
            moved += 1
            moved_from = current
            client_note = f"Moved from {current['name']}"
        elif client_id is not None and asset is not None and asset.client_id is None:
            asset.client_id = client_id
            asset.updated_at = now
            client_note = f"Client set to {_client_ref(client_id)['name']}"
        asset_created = tag_changed = False
        # the model the row ends up with (crate estimate); None = unknown
        model_id = getattr(asset, "model_id", None)
        match_method = "existing_asset" if asset is not None else "none"
        make_model_final = ""

        if asset is None:
            model_obj = None
            if r["make_model_str"]:
                mm_key = normalize_model_key(r["make_model_str"])
                # A verbatim catalog name (or alias) wins outright; the
                # normalized map is the fallback and may have dropped the
                # key as ambiguous. `resolved_cache` holds matches this
                # same run already found through the RESOLVED display name
                # below — checked here, before the guarded normalized map,
                # so a repeat of this row's exact string reuses that result
                # without ever writing back into `model_map`.
                matched = (literal_map.get(r["make_model_str"].lower())
                           or resolved_cache.get(mm_key)
                           or model_map.get(mm_key))
                if matched is None:
                    mk, md = resolve_make_model_for_creation(
                        r["asset_make"], r["asset_model"])
                    resolved_display = f"{mk} {md}".strip()
                    resolved_key = normalize_model_key(resolved_display)
                    matched = (literal_map.get(resolved_display.lower())
                               or model_map.get(resolved_key))
                    if matched is not None:
                        resolved_cache[mm_key] = matched
                if matched is not None:
                    model_obj, match_method, make_model_final = matched
                elif force:
                    note = ("FORCED: hybrid mode creation (fuzzy match not "
                            "found) for move F-T"
                            if make_model_mode == "hybrid"
                            else "FORCED: make model creation for move F-T")
                    make_model_final = resolved_display
                    if write:
                        model_obj = AssetModel(make=mk, model=md,
                                               knowledge=note)
                        db.add(model_obj)
                        await db.flush()
                    match_method = "force_created"
                    model_map[mm_key] = model_map[resolved_key] = (
                        model_obj, "force_created", make_model_final)
                    created_models.append(make_model_final)
                else:
                    review += 1
                    message = (f"Make/Model '{r['make_model_str']}' "
                               "not found — needs review")
                    if notes:
                        message = f"{message}. " + "; ".join(notes)
                    details.append({
                        "row": r["row"], "serial_number": serial,
                        "status": "review",
                        "message": message,
                        "match_method": "review",
                        "serial_generated": r["serial_generated"],
                        "make_model": r["make_model_str"],
                        "suggested_make": mk,
                        "suggested_model": md})
                    return
            model_id = getattr(model_obj, "id", None)
            if write:
                asset = Asset(
                    serial_number=serial, name=r["asset_name"],
                    rfid_tag=rfid_to_write,
                    pod_number=r["source_pod"],
                    model_id=model_obj.id if model_obj is not None else None,
                    client_id=client_id,
                    source="import", source_ref=source_label or None,
                    created_by=added_by)
                db.add(asset)
                await db.flush()
            else:
                asset = _SimAsset(serial, rfid_tag=rfid_to_write, model_id=model_id,
                                  pod_number=r["source_pod"], client_id=client_id)
            asset_created = True
            assets[serial] = asset
            if rfid_to_write:
                rfid_map[rfid_key(rfid_to_write)] = asset
        elif rfid_to_write:
            rfid_map[rfid_key(rfid_to_write)] = asset
            if asset.rfid_tag != rfid_to_write:
                asset.rfid_tag = rfid_to_write
                asset.updated_at = now
                tag_changed = True

        assoc = roster.get(serial)
        added = assoc is None
        if added:
            if write:
                assoc = InitiativeAsset(
                    initiative_id=initiative_id, asset_id=asset.id, added_by=added_by,
                    status="loaded_in_system", vendor_involved=False, updated_at=now)
                db.add(assoc)
            else:
                assoc = _SimRosterRow()
            roster[serial] = assoc
        changes = ft_record.changed(assoc, ft_record.roster_values(r, assoc))
        _write_roster_row(assoc, r, changes, now)
        # The import states where the asset is today, but a list sent again
        # with the same pod says nothing new: the asset may have moved since.
        # A blank cell never clears a known pod.
        if ("source_pod" in changes and r["source_pod"]
                and asset.pod_number != r["source_pod"]):
            asset.pod_number = r["source_pod"]
            asset.updated_at = now

        if added:
            created += 1
            status, message = "created", "Asset added to move"
        elif changes or tag_changed or client_note is not None:
            updated += 1
            status, message = "updated", "Asset updated in move"
            if tag_changed:
                notes.insert(0, "RFID tag changed")
            if changes:
                notes.insert(0, ft_record.describe(changes))
        else:
            unchanged += 1
            status, message = "unchanged", "No changes"

        if client_note is not None:
            notes.insert(0, client_note)
        if notes:
            message = f"{message}. " + "; ".join(notes)
        detail = {
            "row": r["row"], "serial_number": serial, "status": status,
            "message": message,
            "asset_id": str(asset.id) if getattr(asset, "id", None) else None,
            "asset_created": asset_created,
            "serial_generated": r["serial_generated"],
            "match_method": match_method,
            "make_model_final": make_model_final,
            "model_id": str(model_id) if model_id else None}
        if moved_from is not None:
            detail["client_moved_from"] = moved_from
        details.append(detail)
        imported_owners.append(r.get("owner"))

    async def _finish_batch() -> None:
        # resolve each written row's Owner against its client's groups, and
        # queue new labels for the assets whose location changed, in the same
        # transaction as the rows (so a commit never leaves them stale)
        if touched:
            await db.flush()
            await rematch_rows(db, [a.id for a in touched])
            await queue_location_refresh(db, initiative_id, relocated)
            touched.clear()
            relocated.clear()

    every = progress_every or BATCH_SIZE       # read at call time: tests patch BATCH_SIZE
    for r in rows:
        processed += 1
        await _one_row(r)
        if write and processed % every == 0:
            await _finish_batch()
            if progress is not None:
                await progress(processed, created, updated, errors)
            if commit:
                await db.commit()
            if is_cancelled is not None and await is_cancelled():
                cancelled = True
                break

    summary = {"total_rows": len(rows), "processed_rows": processed,
               "created": created, "updated": updated, "unchanged": unchanged,
               "review": review, "errors": errors}
    if created_models:
        summary["models_created"] = len(created_models)
    summary["client_id"] = str(client_id) if client_id else None
    if write:
        summary["moved"] = moved
        summary["skipped"] = skipped
    else:
        summary["conflicts"] = conflicts
    if client_id is not None:
        # the check counts the whole file; the import only the rows it wrote
        # (skipped, review and error rows never reach the client's groups)
        summary["owner_unmatched"] = await unmatched_owner_count(
            db, client_id, imported_owners if write else [r.get("owner") for r in rows])

    if write and not cancelled:
        placement = await recheck_placement(db, initiative_id)
        summary["collisions_flagged"] = placement["collisions"]
        summary["orphans_flagged"] = placement["orphans"]
        audit(db, actor_id=actor, entity_type="initiative",
              entity_id=str(initiative_id), action="asset_import",
              changes={**summary, "source": source_label})
    if write:
        await _finish_batch()
        if progress is not None:
            await progress(processed, created, updated, errors)
        if commit:
            await db.commit()
    return {"summary": summary, "details": details, "cancelled": cancelled}
