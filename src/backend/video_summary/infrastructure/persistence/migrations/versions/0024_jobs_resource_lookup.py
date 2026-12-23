"""Resource-scoped job lookups without scanning the workspace history."""

from alembic import op

revision = "0024_jobs_resource_lookup"
down_revision = "0023_courseware_decks"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "ix_jobs_resource_created",
        "jobs",
        ["workspace_id", "resource_id", "operation", "created_at"],
    )


def downgrade():
    op.drop_index("ix_jobs_resource_created", table_name="jobs")
