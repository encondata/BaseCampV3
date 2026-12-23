"""Cascade delete: what else dies when a god-mode reconcile target dies.

The walk below is the single source of truth for both the preview a
developer confirms and the statements that actually run, so the two can
never disagree. It is deliberately schema-driven rather than a hand-kept
list of tables: a new table with a required foreign key joins the cascade
the moment it exists. What to do about a nullable one follows from the
schema too: its ON DELETE rule, and the CHECKs the models declare
(test_models_declare_every_check_on_a_nullable_fk keeps those complete).
DELETED_WITH_TARGET is the one exception by hand."""

import re
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ColumnElement,
    String,
    and_,
    case,
    cast,
    delete,
    exists,
    false,
    func,
    literal_column,
    not_,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.sql.schema import Column, Table

from serversherpa.db.models import Base

# How many levels of dependent rows the walk will follow before giving up.
# Six is far beyond anything in this schema (the deepest real chain is
# person -> user_accounts -> auth_sessions, i.e. two) and exists so a
# future circular structure fails loudly instead of spinning.
MAX_DEPTH = 6

# Tables whose rows are never deleted as collateral, whatever the schema
# says. Deleting a record must not delete the record of deleting it.
NEVER_PURGE = frozenset({"audit_log"})

# Nullable references whose rows are deleted along with the record they point
# at, because a NULL there would be wrong or unsafe:
# - A contact's role and profile at a client or partner mean nothing without
#   it, and CHECKs on both tables require the column.
# - auth_sessions.initiative_id locks a move-password kiosk sign-in to its
#   move. NULL means "not locked", so nulling it would open every move to that
#   kiosk; deleting the session signs it out.
# Matched on table AND column: a role also points at whoever granted or
# revoked it, and must outlive them.
DELETED_WITH_TARGET = frozenset({
    ("person_roles", "client_id"), ("person_roles", "partner_id"),
    ("contact_profiles", "client_id"), ("contact_profiles", "partner_id"),
    ("auth_sessions", "initiative_id"),
})

# How to render a human label for a row in a referencing table. Unmapped
# tables fall back to the row's own primary key, stringified — never blank.
_NAME_LABELED = {"initiatives", "sites", "containers", "clients", "partners"}


def label_expr(table: Table):
    if table.name in _NAME_LABELED:
        return table.c.name
    if table.name == "assets":
        return func.coalesce(table.c.serial_number, table.c.name)
    if table.name == "people":
        return table.c.first_name + " " + table.c.last_name
    if table.name == "asset_models":
        return table.c.make + " " + table.c.model
    pk = next(iter(table.primary_key.columns))
    return cast(pk, String)


def deleted_with_target(col: Column) -> bool:
    """True for a reference whose rows go with the record they point at."""
    return (col.table.name, col.name) in DELETED_WITH_TARGET


# Columns of one table to null, each with the doomed key values it is nulled
# for: a row keeps a value that isn't among them.
Clears = dict[Column, list]


def _checks_on(table: Table, columns: Iterable[Column]) -> list[str]:
    """The SQL of every CHECK on `table` that mentions one of `columns`."""
    return [
        str(constraint.sqltext) for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
        and any(re.search(rf"\b{re.escape(col.name)}\b", str(constraint.sqltext))
                for col in columns)]


def _pointing(clears: Clears) -> ColumnElement[bool]:
    """The rows that `clears` would change."""
    return or_(*(col.in_(values) for col, values in clears.items()))


def _nulled(clears: Clears) -> dict[Column, ColumnElement]:
    """Each column's value once `clears` is applied."""
    return {col: case((col.in_(values), None), else_=col)
            for col, values in clears.items()}


def _refused(table: Table, clears: Clears, columns: Iterable[Column]) -> ColumnElement[bool]:
    """The rows of `table` that a CHECK mentioning one of `columns` would
    refuse once all of `clears` is applied. The CHECK's own SQL is run over
    the rows as they would look, because mentioning a column proves nothing:
    person_roles_revoke_pair_check names granted_by, yet always holds when it
    is empty."""
    checks = _checks_on(table, columns)
    if not checks:
        return false()
    nulled = _nulled(clears)
    after = (select(*(nulled[col].label(col.name) if col in nulled else col
                      for col in table.columns))
             .where(_pointing(clears)).subquery("after_clearing"))
    key = table.primary_key.columns
    return tuple_(*key).in_(
        select(*(after.c[col.name] for col in key))
        # a CHECK passes on NULL, so only false counts
        .where(or_(*(literal_column(f"({check})", Boolean).is_(False)
                     for check in checks))))


async def guarded_columns(
    db, table: Table, clears: Clears, gone: ColumnElement[bool],
) -> set[Column]:
    """The columns of `clears` that a CHECK keeps non-null: nulling them would
    break it on at least one row (processed_scans_match_target_chk and the
    column its match_type names). `gone` picks out rows the same delete
    removes anyway; what a CHECK says about those doesn't matter."""
    return {
        col for col, values in clears.items()
        if _checks_on(table, [col]) and await db.scalar(select(exists().where(
            col.in_(values), gone.is_not(True), _refused(table, clears, [col]))))}


def clearable(table: Table, clears: Clears) -> ColumnElement[bool]:
    """The rows of `table` that every CHECK would still accept after `clears`."""
    return not_(_refused(table, clears, clears))


async def clear_columns(db, table: Table, clears: Clears) -> dict[str, int]:
    """Null every column of `clears` where it points at a doomed record, and
    return how many rows each one was nulled on, keyed "table.column".

    One UPDATE for the whole table, because Postgres tests a CHECK after each
    statement: a role that one person granted and revoked is legal only once
    both columns are empty. A row that isn't `clearable` is left alone. It
    either goes with the delete or, through its foreign key, stops it."""
    accepted = clearable(table, clears)
    counts: dict[str, int] = {}
    for col, values in clears.items():
        count = await db.scalar(select(func.count()).select_from(table)
                                .where(col.in_(values), accepted))
        if count:
            counts[f"{table.name}.{col.name}"] = count
    if counts:
        await db.execute(update(table).where(_pointing(clears), accepted).values(
            {col.name: value for col, value in _nulled(clears).items()}))
    return counts


def references_to(table: Table) -> Iterator[tuple[Table, Column, Column]]:
    """Yields (child_table, child_column, parent_column) for every column
    anywhere in the schema whose foreign key targets a primary-key column
    of `table` — the mechanism behind reference discovery, force-null and
    the cascade walk alike."""
    pk_cols = set(table.primary_key.columns)
    for other in Base.metadata.tables.values():
        for fk in other.foreign_keys:
            if fk.column in pk_cols:
                yield other, fk.parent, fk.column


@dataclass(frozen=True)
class CascadeStep:
    """One (table, column) the cascade touches, and how."""

    table: str
    column: str
    action: str          # purge | clear | db_cascade | db_set_null
    count: int
    labels: list[str]
    depth: int


@dataclass
class CascadePlan:
    entity_type: str
    entity_id: uuid.UUID
    label: str
    steps: list[CascadeStep]
    blocked: list[str]
    total_rows_deleted: int
    total_rows_cleared: int
    # Rows the DATABASE destroys via ON DELETE CASCADE — not counted in
    # total_rows_deleted (which is only what this walk's own DELETEs
    # remove), but just as gone. Kept separate so a caller can report the
    # two truthfully instead of picking one.
    total_rows_db_deleted: int


@dataclass
class _Level:
    """Internal: a step plus the live key values it applies to and the rows
    that picks out, so the preview counts exactly what the executor acts on.
    `parent` is the purge whose rows these point at, None for the record
    itself: it says when the database's ON DELETE rule runs."""

    table: Table
    column: Column
    action: str
    parent_values: list
    depth: int
    rows: ColumnElement[bool]
    parent: "_Level | None"


def _clears_by_table(levels: list[_Level]) -> dict[Table, Clears]:
    """Every column the walk would clear, grouped by table."""
    out: dict[Table, Clears] = {}
    for level in levels:
        if level.action == "clear":
            out.setdefault(level.table, {})[level.column] = level.parent_values
    return out


async def _refuse_guarded_clears(
    db, levels: list[_Level], blocked: list[str],
) -> list[_Level]:
    """The walk's last step: drop each "clear" a CHECK won't allow and say why
    in `blocked`. It has to wait for the whole walk, because it depends on
    which other columns of the row are cleared and whether the row is deleted
    anyway (a role its own holder revoked goes with them)."""
    for table, clears in _clears_by_table(levels).items():
        gone = or_(false(), *(level.rows for level in levels if level.table is table
                              and level.action in ("purge", "db_cascade")))
        guarded = await guarded_columns(db, table, clears, gone)
        blocked.extend(
            f"{table.name}.{col.name} is kept non-null by a database rule, so "
            f"the cascade will not touch the {table.name} rows blocking it"
            for col in clears if col in guarded)
        levels = [level for level in levels
                  if not (level.action == "clear" and level.column in guarded)]
    for table, clears in _clears_by_table(levels).items():
        accepted = clearable(table, clears)
        for level in levels:
            if level.table is table and level.action == "clear":
                level.rows = and_(level.rows, accepted)
    return levels


def fk_ondelete(table: Table, col: Column) -> str | None:
    for fk in table.foreign_keys:
        if fk.parent is col:
            return (fk.ondelete or "").upper() or None
    return None


async def collect_levels(
    db, table: Table, entity_id, *, max_depth: int = MAX_DEPTH,
    protected_tables: frozenset[str] = frozenset(),
) -> tuple[list[_Level], list[str]]:
    """Breadth-first walk from one doomed row. Returns the levels to act on
    and the reasons, if any, the cascade must refuse to run.

    `protected_tables` names tables whose rows are records in their own
    right (the reconcile-able entities). Reaching one is a refusal, not a
    purge: deleting a person must never quietly delete a site."""
    levels: list[_Level] = []
    blocked: list[str] = []
    seen: set[tuple[str, str]] = set()
    pk_col = next(iter(table.primary_key.columns))
    # The last item is the purge level that dooms `values`' own rows. The
    # root entity has none — the caller deletes it separately — but every
    # table this walk recurses into does, since recursion only ever follows
    # a purge.
    frontier: list[tuple[Table, Column, list, int, _Level | None]] = [
        (table, pk_col, [entity_id], 0, None)]

    while frontier:
        parent_table, parent_key, values, depth, parent = frontier.pop(0)
        if not values:
            continue
        if depth > max_depth:
            blocked.append(
                f"{parent_table.name}: exceeds the max depth of {max_depth} "
                "levels of dependent rows — refusing to walk further")
            continue
        for child_table, child_col, target_col in references_to(parent_table):
            key = (child_table.name, child_col.name)
            if key in seen:
                continue
            if target_col is not parent_key:
                blocked.append(
                    f"{child_table.name}.{child_col.name} references "
                    f"{parent_table.name}.{target_col.name}, which this walk "
                    "does not track")
                seen.add(key)
                continue
            if child_table is parent_table and parent is not None:
                # A self-reference inside a table this cascade is already
                # purging (auth_sessions.replaced_by, say) needs no clear
                # step at all: the purge below deletes every row in
                # `values` — referencer and referenced alike — in one
                # DELETE statement, and a plain NO ACTION foreign key is
                # checked at end of statement, so both ends going together
                # satisfies it without ever nulling anything first. A
                # self-reference on the ROOT table (people.created_by
                # pointing at the doomed person from another person's row)
                # does not take this branch — parent is None there — and
                # still falls through to an ordinary clear/purge
                # classification below.
                seen.add(key)
                continue
            count = await db.scalar(
                select(func.count()).select_from(child_table)
                .where(child_col.in_(values)))
            if not count:
                continue
            seen.add(key)
            ondelete = fk_ondelete(child_table, child_col)
            # NEVER_PURGE is checked before the ON DELETE branches below, not
            # after: today audit_log.actor_person_id is nullable with no
            # ondelete, so it falls all the way through to "clear" and this
            # guard never fires for it — that is correct and must keep
            # working. But if a future migration ever puts ON DELETE CASCADE
            # on an audit_log foreign key, that FK must still be refused
            # rather than classified db_cascade: letting Postgres silently
            # delete the record of the deletion is exactly what this guard
            # exists to prevent, and it can only prevent it by outranking
            # the db_cascade branch rather than following it.
            if child_table.name in NEVER_PURGE and (
                    not child_col.nullable or ondelete == "CASCADE"):
                blocked.append(
                    f"{child_table.name}.{child_col.name} is required and "
                    f"{child_table.name} is never deleted")
                continue
            if ondelete == "CASCADE":
                action = "db_cascade"
            elif ondelete == "SET NULL":
                action = "db_set_null"
            elif child_col.nullable and not deleted_with_target(child_col):
                # refused at the end if a CHECK won't have it
                action = "clear"
            elif child_table.name in protected_tables:
                # A record that can be marked for deletion in its own right
                # is never collateral: mark and reconcile it separately.
                blocked.append(
                    f"{child_table.name} rows point at this record and are "
                    "themselves deletable records — mark them for deletion "
                    "on their own instead")
                continue
            else:
                action = "purge"
            level = _Level(table=child_table, column=child_col,
                           action=action, parent_values=list(values),
                           depth=depth, rows=child_col.in_(values), parent=parent)
            levels.append(level)
            if action != "purge" or child_table is parent_table:
                continue
            child_pk = next(iter(child_table.primary_key.columns))
            if not any(True for _ in references_to(child_table)):
                continue
            child_ids = list(await db.scalars(
                select(child_pk).where(child_col.in_(values))))
            frontier.append((child_table, child_pk, child_ids, depth + 1, level))
    return await _refuse_guarded_clears(db, levels, blocked), blocked


def _in_run_order(levels: list[_Level]) -> list[_Level]:
    """The levels in the order the delete gets to them. Clears come first, at
    any depth: a nulled column never blocks a delete. Then the purges, deepest
    first, so children die before their parents, each followed by what the
    database does because of it. What it does for the record itself is last."""
    def by_database(parent: _Level | None) -> list[_Level]:
        # a row the same delete both removes and clears is simply removed
        return sorted((level for level in levels if level.parent is parent
                       and level.action in ("db_cascade", "db_set_null")),
                      key=lambda level: level.action != "db_cascade")

    ordered = [level for level in levels if level.action == "clear"]
    for purge in sorted((level for level in levels if level.action == "purge"),
                        key=lambda level: -level.depth):
        ordered += [purge, *by_database(purge)]
    return ordered + by_database(None)


@dataclass
class _Step:
    """Internal: a level, the rows it still finds when its turn comes, and how
    many those are."""

    level: _Level
    rows: ColumnElement[bool]
    count: int


async def _count_steps(db, levels: list[_Level]) -> list[_Step]:
    """What each level does, in run order; one that finds nothing is left out.
    The preview and the audit row both come from here.

    A row reached by two paths counts in the first step that removes it (a
    learn site session goes with the code it was opened with, before the
    delete through its person_id), because later steps don't find it. It can
    still count as cleared before that: a time entry someone clocked and
    approved themselves is cleared, then deleted."""
    steps: list[_Step] = []
    removed: dict[Table, list[ColumnElement[bool]]] = {}
    for level in _in_run_order(levels):
        rows = and_(level.rows, *(earlier.is_not(True)
                                  for earlier in removed.get(level.table, [])))
        count = await db.scalar(
            select(func.count()).select_from(level.table).where(rows))
        if count:
            steps.append(_Step(level, rows, count))
        if level.action in ("purge", "db_cascade"):
            removed.setdefault(level.table, []).append(level.rows)
    return steps


def _tally(steps: list[_Step], action: str) -> dict[str, int]:
    """The rows one kind of step touches: per table when it deletes them, per
    "table.column" when it clears a reference on them."""
    counts: dict[str, int] = {}
    for step in steps:
        if step.level.action == action:
            key = step.level.table.name
            if action in ("clear", "db_set_null"):
                key = f"{key}.{step.level.column.name}"
            counts[key] = counts.get(key, 0) + step.count
    return counts


async def plan_cascade(
    db, model: type, entity_id, *, entity_type: str, label: str,
    max_depth: int = MAX_DEPTH,
    protected_tables: frozenset[str] = frozenset(),
) -> CascadePlan:
    """The preview: the rows the cascade would delete or clear, per table and
    column, with counts and up to three sample labels each. Writes nothing.

    Rows the database deletes or clears itself (ON DELETE) are listed when
    they point at the record or at a row this walk deletes. What the database
    does below those (rows pointing at a row IT deletes) is not listed."""
    levels, blocked = await collect_levels(
        db, model.__table__, entity_id, max_depth=max_depth,
        protected_tables=protected_tables)
    counted = await _count_steps(db, levels)
    steps = [
        CascadeStep(
            table=step.level.table.name, column=step.level.column.name,
            action=step.level.action, count=step.count, depth=step.level.depth,
            labels=[str(v) for v in await db.scalars(
                select(label_expr(step.level.table)).select_from(step.level.table)
                .where(step.rows).limit(3))])
        for step in counted]
    steps.sort(key=lambda s: (s.action != "purge", -s.depth, s.table))
    return CascadePlan(
        entity_type=entity_type, entity_id=entity_id, label=label,
        steps=steps, blocked=blocked,
        total_rows_deleted=sum(_tally(counted, "purge").values()),
        total_rows_cleared=sum(_tally(counted, "clear").values()),
        total_rows_db_deleted=sum(_tally(counted, "db_cascade").values()))


class CascadeBlocked(Exception):
    """The walk found something it will not destroy. Carries every reason
    so the caller can show them all rather than the first."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


async def execute_cascade(
    db, model: type, entity_id, *, max_depth: int = MAX_DEPTH,
    protected_tables: frozenset[str] = frozenset(),
) -> dict[str, dict[str, int]]:
    """Apply the cascade for one doomed row: clear every detachable
    reference, then delete dependent rows deepest-first. The caller deletes
    the target row itself and owns the transaction — nothing here commits.

    The walk is repeated against live rows rather than replaying the
    preview's identifiers, so a row added since the preview is destroyed
    too. Returns the counts of the same steps as the preview, taken just
    before the first statement: `deleted_rows` and `cleared_references` are
    this function's own statements, the `db_` pair is what the database's ON
    DELETE rules do. A row another transaction commits after that count may
    still be deleted without being in it."""
    levels, blocked = await collect_levels(
        db, model.__table__, entity_id, max_depth=max_depth,
        protected_tables=protected_tables)
    if blocked:
        raise CascadeBlocked(blocked)

    steps = await _count_steps(db, levels)
    # (A self-reference inside a table this cascade purges — auth_sessions.
    # replaced_by, say — never shows up here: collect_levels skips it
    # because the purge below deletes both ends of that reference in the
    # same statement.)
    for table, clears in _clears_by_table(levels).items():
        await clear_columns(db, table, clears)
    for level in _in_run_order(levels):
        if level.action == "purge":
            await db.execute(delete(level.table).where(level.rows))
    await db.flush()
    return {"deleted_rows": _tally(steps, "purge"),
            "cleared_references": _tally(steps, "clear"),
            "db_deleted_rows": _tally(steps, "db_cascade"),
            "db_cleared_references": _tally(steps, "db_set_null")}
