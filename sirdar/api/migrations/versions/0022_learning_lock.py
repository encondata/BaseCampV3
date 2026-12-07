"""The Learning lock: environments.learning_locked_at, when a deploy first
started Learning there (step 10 Start services succeeded with learn in its
apps) or Adopt took an environment that runs it. While it is set, learn and
the wiki it needs stay on; a cleanup (back to never deployed) clears it.

Every environment that runs learn and has run it gets the lock now: a
commit recorded, or a Start services that succeeded (a first deploy that
failed after step 10). Its Learning data is in its database.

Also deployments.apps: the apps a deployment's Render config wrote into the
host's .env. A Retry that would start after Render config is refused once
Learning was turned on or off since. NULL on every deployment from before.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-07
"""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE environments ADD COLUMN learning_locked_at timestamptz;
        UPDATE environments e SET learning_locked_at = now()
         WHERE 'learn' = ANY (e.apps)
           AND (e.current_sha IS NOT NULL
                OR EXISTS (SELECT 1 FROM deployment_steps s
                             JOIN deployments d ON d.id = s.deployment_id
                            WHERE d.environment_id = e.id AND s.key = 'up'
                              AND s.status = 'succeeded'));
        ALTER TABLE deployments ADD COLUMN apps text[];
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE deployments DROP COLUMN apps")
    op.execute("ALTER TABLE environments DROP COLUMN learning_locked_at")
