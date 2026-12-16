"""Global search and Asset Lookup substring matches use the trigram indexes.

The columns are CITEXT; the indexes are on `col::text`, so only a cast query
can use them. Each test EXPLAINs the exact clause the code runs with seq scans
disabled: if the cast is dropped, the planner has no index to pick.
"""

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import asyncpg

from serversherpa.api.routes.search import asset_match, container_match
from serversherpa.db.models import Asset, Container
from serversherpa.services.asset_lookup import name_match


def _dialect():
    dialect = asyncpg.dialect()
    # the server runs with standard_conforming_strings, so ESCAPE '\\' must
    # not have its backslash doubled when literals are rendered
    dialect._backslash_escapes = False
    return dialect


def _sql(model, clause) -> str:
    return str(select(model.id).where(clause).compile(
        dialect=_dialect(), compile_kwargs={"literal_binds": True}))


async def _plan(db, model, clause) -> str:
    sql = _sql(model, clause)
    await db.execute(text("SET LOCAL enable_seqscan = off"))
    # On an empty table the planner prefers a full scan of the partial unique
    # RFID index to the trigram one. Drop them for this transaction (rolled
    # back below) so the plan shows which trigram indexes the clause can use.
    await db.execute(text("DROP INDEX assets_rfid_uniq, containers_rfid_uniq"))
    try:
        rows = (await db.execute(text("EXPLAIN " + sql))).scalars().all()
    finally:
        await db.rollback()
    return "\n".join(rows)


async def test_global_search_asset_match_uses_trigram_indexes(db):
    plan = await _plan(db, Asset, asset_match("%abc%", 3))
    for name in ("ix_assets_name_trgm", "ix_assets_serial_number_trgm",
                 "ix_assets_rfid_tag_trgm"):
        assert name in plan, plan


async def test_global_search_container_match_uses_trigram_indexes(db):
    plan = await _plan(db, Container, container_match("%abc%", 3))
    for name in ("ix_containers_name_trgm", "ix_containers_rfid_tag_trgm"):
        assert name in plan, plan


async def test_asset_lookup_name_fallback_uses_trigram_index(db):
    plan = await _plan(db, Asset, name_match("abc"))
    assert "ix_assets_name_trgm" in plan, plan


# 1-2 character terms have no trigrams: the plain citext column keeps them off
# the GIN index (and gives them their own prepared statement).
def test_short_terms_are_not_cast_to_text():
    for term in ("a", "ab"):
        needle = f"%{term}%"
        assert "AS TEXT" not in _sql(Asset, asset_match(needle, len(term))).upper()
        assert "AS TEXT" not in _sql(Container, container_match(needle, len(term))).upper()
        assert "AS TEXT" not in _sql(Asset, name_match(term)).upper()


def test_three_char_terms_are_cast_to_text():
    assert _sql(Asset, asset_match("%abc%", 3)).upper().count("AS TEXT") == 3
    assert _sql(Container, container_match("%abc%", 3)).upper().count("AS TEXT") == 2
    assert "AS TEXT" in _sql(Asset, name_match("abc")).upper()
