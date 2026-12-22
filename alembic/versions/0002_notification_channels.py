from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_notification_channels"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("notification_channels",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("type", sa.String(20), nullable=False), sa.Column("target", sa.String(2048), nullable=False),
        sa.Column("secret", sa.String(128)), sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("type IN ('email', 'webhook')", name="ck_channel_type"),
        sa.UniqueConstraint("user_id", "type", "target", name="uq_channel_user_type_target"))
    op.create_table("endpoint_channels",
        sa.Column("endpoint_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("endpoints.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("channel_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("notification_channels.id", ondelete="CASCADE"), primary_key=True))
    op.create_table("notification_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("endpoint_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("endpoints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("notification_channels.id", ondelete="SET NULL")),
        sa.Column("channel_type", sa.String(20), nullable=False), sa.Column("channel_target_snapshot", sa.String(2048), nullable=False),
        sa.Column("event", sa.String(40), nullable=False), sa.Column("reference_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False), sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.String(500)), sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('sent', 'failed', 'dead')", name="ck_notification_status"))
    op.create_index("idx_notification_endpoint_created", "notification_log", ["endpoint_id", sa.text("created_at DESC")])
    op.execute("""
        INSERT INTO notification_channels (id, user_id, type, target, secret, is_active, created_at)
        SELECT gen_random_uuid(), user_id, 'webhook', webhook_url, gen_random_uuid()::text, true, now()
        FROM endpoints WHERE webhook_url IS NOT NULL
        ON CONFLICT (user_id, type, target) DO NOTHING
    """)
    op.execute("""
        INSERT INTO endpoint_channels (endpoint_id, channel_id)
        SELECT e.id, c.id FROM endpoints e JOIN notification_channels c
          ON c.user_id = e.user_id AND c.type = 'webhook' AND c.target = e.webhook_url
        WHERE e.webhook_url IS NOT NULL ON CONFLICT DO NOTHING
    """)
    op.drop_column("endpoints", "webhook_url")


def downgrade() -> None:
    op.add_column("endpoints", sa.Column("webhook_url", sa.String(2048)))
    op.execute("""
        UPDATE endpoints e SET webhook_url = c.target
        FROM endpoint_channels ec JOIN notification_channels c ON c.id = ec.channel_id
        WHERE ec.endpoint_id = e.id AND c.type = 'webhook'
          AND ec.channel_id = (SELECT ec2.channel_id FROM endpoint_channels ec2
              JOIN notification_channels c2 ON c2.id = ec2.channel_id
              WHERE ec2.endpoint_id = e.id AND c2.type = 'webhook' ORDER BY c2.created_at LIMIT 1)
    """)
    op.drop_index("idx_notification_endpoint_created", table_name="notification_log")
    op.drop_table("notification_log")
    op.drop_table("endpoint_channels")
    op.drop_table("notification_channels")
