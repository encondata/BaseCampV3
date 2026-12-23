"""A crate is on one truck at most.

The kiosk moves a crate from one truck to the next, but the portal and the truck import only
added a second link, so a crate could be on two trucks. Everything loads through
trucks/crates.py from now on, and `uq_truck_containers_container_id` (unique, in place of 0135's
plain `ix_truck_containers_container_id`) is the backstop.

Databases may already hold a crate on several trucks. Before the index is built, the link added
last keeps it (`added_at`, then the lower `truck_id`: the truck the portal already shows for it).
Archived and finished trucks count like any other. Each link removed leaves an audit row on the
truck it came off, with no actor.

Rolling back puts the plain index back; links removed by the upgrade stay removed.

Revision ID: 0139
Revises: 0138
Create Date: 2026-12-22
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0139"
down_revision: str | None = "0138"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nobody may add a second link between the clean-up and the index. Readers wait too: DROP
    # INDEX needs this lock anyway, and taking it only then could deadlock with a request of the
    # API still running that has read the table and goes on to write to it.
    op.execute("LOCK TABLE truck_containers IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        WITH ranked AS (
            SELECT truck_id, container_id, row_number() OVER (
                PARTITION BY container_id ORDER BY added_at DESC, truck_id) AS n
            FROM truck_containers),
        removed AS (
            DELETE FROM truck_containers link USING ranked
            WHERE link.truck_id = ranked.truck_id
              AND link.container_id = ranked.container_id AND ranked.n > 1
            RETURNING link.truck_id, link.container_id)
        INSERT INTO audit_log (entity_type, entity_id, action, changes)
        SELECT 'truck', removed.truck_id::text, 'update', jsonb_build_object(
            'containers', jsonb_build_object(
                'from', jsonb_build_array(containers.name::text), 'to', jsonb_build_array()),
            'note', 'The crate was on two trucks; the most recent one keeps it.')
        FROM removed JOIN containers ON containers.id = removed.container_id
    """)
    op.execute("DROP INDEX ix_truck_containers_container_id")
    op.execute("CREATE UNIQUE INDEX uq_truck_containers_container_id "
               "ON truck_containers (container_id)")


def downgrade() -> None:
    # DROP INDEX first: it takes the lock the upgrade asks for, so nothing is raised here either.
    op.execute("DROP INDEX uq_truck_containers_container_id")
    op.execute("CREATE INDEX ix_truck_containers_container_id "
               "ON truck_containers USING btree (container_id)")
