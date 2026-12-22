from alembic import op
import sqlalchemy as sa

revision = "0004_dashboard_indexes"
down_revision = "0003_ssl_monitoring"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("idx_incidents_endpoint_started", "incidents", ["endpoint_id", sa.text("started_at DESC")])
    op.add_column("endpoints", sa.Column("last_error", sa.String(500)))


def downgrade() -> None:
    op.drop_column("endpoints", "last_error")
    op.drop_index("idx_incidents_endpoint_started", table_name="incidents")
