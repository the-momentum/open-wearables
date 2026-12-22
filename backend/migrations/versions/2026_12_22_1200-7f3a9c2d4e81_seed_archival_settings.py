"""seed the default archival settings row

Revision ID: 7f3a9c2d4e81
Revises: 0b1e044e76aa

Archival settings are a singleton row (id=1). Roll-up, the aggregate backfill and
GET /api/v1/settings/archival all read it with .one(), so they failed with NoResultFound
until scripts/init/seed_archival_settings.py ran at the end of scripts/start/app.sh.
Seeding the row here makes it exist as soon as the schema does, independent of startup.
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7f3a9c2d4e81"
down_revision: Union[str, None] = "0b1e044e76aa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Same defaults as the model/former seed script: roll-up on, history roll-up off, keep samples.
    # DO NOTHING keeps an existing row (and any settings the admin changed) untouched.
    op.execute("""
        INSERT INTO archival_settings (id, rollup_enabled, history_rollup_enabled, delete_after_days)
        VALUES (1, true, false, NULL)
        ON CONFLICT (id) DO NOTHING
    """)


def downgrade() -> None:
    # Keep the row: it is application data, and the earlier schema and code read it too.
    pass
