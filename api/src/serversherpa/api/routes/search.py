"""Global search — one endpoint the topbar queries as you type.

Grows a section per entity as they land (users today; clients, projects,
sites, assets later). Results are scoped by the caller's roles.
"""

from fastapi import APIRouter, Query
from sqlalchemy import Text, cast, func, or_, select

from serversherpa.access.scope import scope_conditions
from serversherpa.api.deps import CurrentUser, DbSession
from serversherpa.api.schemas import SearchOut, SearchResult
from serversherpa.db.models import (
    Asset,
    AssetModel,
    AssetModelAlias,
    Client,
    Container,
    Initiative,
    Partner,
    Person,
    Site,
    StatusValue,
    UserAccount,
)
from serversherpa.db.ordering import natural
from serversherpa.services.asset_lookup import MIN_TRIGRAM_CHARS
from serversherpa.services.move_password import KIOSK_MOVE_SOURCE

router = APIRouter(prefix="/search", tags=["search"])

LIMIT_PER_KIND = 8


def _text_if_indexable(column, term_len: int):
    """CITEXT column cast to text so the `col::text` trigram index applies, but
    only for terms long enough to have trigrams. Shorter terms keep the plain
    column (a seq scan is cheapest); the different SQL text also gives each
    shape its own prepared statement, so a cached generic plan cannot force
    the trigram index onto a 1-2 character term."""
    return cast(column, Text) if term_len >= MIN_TRIGRAM_CHARS else column


def asset_match(needle: str, term_len: int):
    """Asset serial / name / RFID substring match. These columns are CITEXT and
    the trigram indexes are on `col::text`, so the column (not the pattern) is
    cast to text. `term_len` is the length of the search term inside `needle`."""
    return or_(
        _text_if_indexable(Asset.serial_number, term_len).ilike(needle),
        _text_if_indexable(Asset.name, term_len).ilike(needle),
        _text_if_indexable(Asset.rfid_tag, term_len).ilike(needle),
    )


def container_match(needle: str, term_len: int):
    """Container name / RFID substring match (cast for the trigram indexes)."""
    return or_(
        _text_if_indexable(Container.name, term_len).ilike(needle),
        _text_if_indexable(Container.rfid_tag, term_len).ilike(needle),
    )


@router.get("", response_model=SearchOut)
async def global_search(
    user: CurrentUser,
    db: DbSession,
    q: str = Query(min_length=1, max_length=120),
) -> SearchOut:
    term = q.strip()
    needle = f"%{term}%"
    results: list[SearchResult] = []

    # people with accounts — gated on users:view
    if user.access.can("users", "view"):
        query = (
            select(Person, UserAccount)
            .join(UserAccount, UserAccount.person_id == Person.id)
            .where(Person.source != KIOSK_MOVE_SOURCE)   # a move's hidden kiosk identity
            .where(or_(
                func.concat(Person.first_name, " ", Person.last_name).ilike(needle),
                Person.preferred_name.ilike(needle),
                Person.email.ilike(needle),
                UserAccount.email.ilike(needle),
                Person.job_title.ilike(needle),
                Person.phone.ilike(needle),
            ))
        )
        cond = scope_conditions("users", user.access, user.person.id)
        if cond is not None:
            query = query.where(cond)
        rows = (await db.execute(
            query.order_by(natural(Person.last_name), natural(Person.first_name)).limit(LIMIT_PER_KIND)
        )).all()
        results.extend(
            SearchResult(
                kind="user",
                id=person.id,
                label=person.display_name,
                sub=account.email or person.job_title,
            )
            for person, account in rows
        )

    # sites share the org shape searched here: name/code/city columns,
    # sub = code-or-city; the hard gate keeps org-anchored actors out
    for model, kind, resource in ((Client, "client", "clients"),
                                   (Partner, "partner", "partners"),
                                   (Site, "site", "sites")):
        if not user.access.can(resource, "view"):
            continue
        query = select(model).where(
            or_(model.name.ilike(needle), model.code.ilike(needle),
                model.city.ilike(needle)))
        cond = scope_conditions(resource, user.access, user.person.id)
        if cond is not None:
            query = query.where(cond)
        orgs = (await db.scalars(
            query.order_by(natural(model.name)).limit(LIMIT_PER_KIND)
        )).all()
        results.extend(
            SearchResult(kind=kind, id=o.id, label=o.name,
                         sub=o.code or o.city)
            for o in orgs
        )

    # assets — serial / name / rfid; row-scoped for client actors
    if user.access.can("assets", "view"):
        query = select(Asset).where(asset_match(needle, len(term)))
        cond = scope_conditions("assets", user.access, user.person.id)
        if cond is not None:
            query = query.where(cond)
        assets = (await db.scalars(
            query.order_by(natural(Asset.serial_number), natural(Asset.name))
            .limit(LIMIT_PER_KIND))).all()
        results.extend(
            SearchResult(kind="asset", id=a.id,
                         label=a.serial_number or a.name or str(a.id),
                         sub=a.name if a.serial_number else a.location_detail or None)
            for a in assets
        )

    # asset models — make / model / alias; internal-only resource
    if user.access.can("asset_models", "view"):
        alias_owner = select(AssetModelAlias.model_id).where(
            AssetModelAlias.alias.ilike(needle))
        query = select(AssetModel).where(or_(
            AssetModel.make.ilike(needle),
            AssetModel.model.ilike(needle),
            AssetModel.id.in_(alias_owner),
        ))
        models = (await db.scalars(
            query.order_by(natural(AssetModel.make), natural(AssetModel.model))
            .limit(LIMIT_PER_KIND))).all()
        results.extend(
            SearchResult(kind="asset_model", id=m.id,
                         label=f"{m.make} {m.model}", sub=m.category)
            for m in models
        )

    # containers — name / rfid; internal-only resource, no row scoping
    if user.access.can("containers", "view"):
        query = select(Container).where(container_match(needle, len(term)))
        containers = (await db.scalars(
            query.order_by(natural(Container.name)).limit(LIMIT_PER_KIND))).all()
        results.extend(
            SearchResult(kind="container", id=c.id, label=c.name,
                         sub=c.rfid_tag or "Container")
            for c in containers
        )

    # initiatives — name / location / sky-command ref / client name / site
    # names; row-scoped for client actors (client-visible since the
    # client-anchored initiative-visibility work)
    if user.access.can("initiatives", "view"):
        client_ids = select(Client.id).where(Client.name.ilike(needle))
        site_ids = select(Site.id).where(Site.name.ilike(needle))
        query = select(Initiative).where(or_(
            Initiative.name.ilike(needle),
            Initiative.location.ilike(needle),
            Initiative.sky_command_project_id.ilike(needle),
            Initiative.client_id.in_(client_ids),
            Initiative.site_id.in_(site_ids),
            Initiative.origin_site_id.in_(site_ids),
            Initiative.destination_site_id.in_(site_ids),
        ))
        cond = scope_conditions("initiatives", user.access, user.person.id)
        if cond is not None:
            query = query.where(cond)
        initiatives = (await db.scalars(
            query.order_by(natural(Initiative.name)).limit(LIMIT_PER_KIND))).all()
        type_labels = {s.key: s.label for s in await db.scalars(
            select(StatusValue).where(
                StatusValue.record_type == "initiative_type"))}
        results.extend(
            SearchResult(kind="initiative", id=i.id, label=i.name,
                         sub=type_labels.get(i.initiative_type,
                                             i.initiative_type))
            for i in initiatives
        )

    return SearchOut(results=results)
