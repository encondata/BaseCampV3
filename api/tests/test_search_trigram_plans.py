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


async def _plan(db, model, clause) -> str:
    sql = str(select(model.id).where(clause).compile(
        dialect=asyncpg.dialect(), compile_kwargs={"literal_binds": True}))
    # the literal renderer doubles the backslash in ESCAPE '\\'; Postgres wants one
    sql = sql.replace("ESCAPE '\\\\'", "ESCAPE '\\'")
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
    plan = await _plan(db, Asset, asset_match("%abc%"))
    for name in ("ix_assets_name_trgm", "ix_assets_serial_number_trgm",
                 "ix_assets_rfid_tag_trgm"):
        assert name in plan, plan


async def test_global_search_container_match_uses_trigram_indexes(db):
    plan = await _plan(db, Container, container_match("%abc%"))
    for name in ("ix_containers_name_trgm", "ix_containers_rfid_tag_trgm"):
        assert name in plan, plan


async def test_asset_lookup_name_fallback_uses_trigram_index(db):
    plan = await _plan(db, Asset, name_match("abc"))
    assert "ix_assets_name_trgm" in plan, plan
