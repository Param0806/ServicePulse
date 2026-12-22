from alembic import op
import sqlalchemy as sa

revision = "0003_ssl_monitoring"
down_revision = "0002_notification_channels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("endpoints", sa.Column("ssl_expires_at", sa.DateTime(timezone=True)))
    op.add_column("endpoints", sa.Column("ssl_checked_at", sa.DateTime(timezone=True)))
    op.add_column("endpoints", sa.Column("ssl_alert_level", sa.Integer(), server_default="0", nullable=False))
    op.add_column("endpoints", sa.Column("ssl_error", sa.String(500)))
    op.add_column("endpoints", sa.Column("ssl_error_hash", sa.String(64)))


def downgrade() -> None:
    op.drop_column("endpoints", "ssl_error_hash")
    op.drop_column("endpoints", "ssl_error")
    op.drop_column("endpoints", "ssl_alert_level")
    op.drop_column("endpoints", "ssl_checked_at")
    op.drop_column("endpoints", "ssl_expires_at")
