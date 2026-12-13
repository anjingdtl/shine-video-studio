"""Share the Relay item ledger with delivery derivatives (including platform M4 owners)."""

import sqlalchemy as sa

from alembic import op

revision = "f180f0010017"
down_revision = "f180f0010016"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("post_enhancement_orders"):
        op.create_table(
            "post_enhancement_orders",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("owner_mode", sa.String(16), nullable=False),
            sa.Column("source_delivery_id", sa.String(36), nullable=False),
            sa.Column("identity", sa.String(64), nullable=False, unique=True),
            sa.Column("plan", sa.JSON, nullable=False),
            sa.Column("requested_by", sa.String(100), nullable=False),
            sa.Column("receipt", sa.JSON),
            sa.Column("cancelled_at", sa.DateTime),
            sa.Column("created_at", sa.DateTime, nullable=False),
        )
        for key in ("project_id", "source_delivery_id"):
            op.create_index(f"ix_post_enhancement_orders_{key}", "post_enhancement_orders", [key])
    if inspector.has_table("relay_upscale_items") and not any(
        col["name"] == "order_id" for col in inspector.get_columns("relay_upscale_items")
    ):
        with op.batch_alter_table("relay_upscale_items") as batch:
            batch.alter_column("job_id", existing_type=sa.String(36), nullable=True)
            batch.add_column(sa.Column("order_id", sa.String(36)))
            batch.add_column(sa.Column("ordinal", sa.Integer))
            batch.create_foreign_key(
                "fk_relay_post_order", "post_enhancement_orders", ["order_id"], ["id"], ondelete="CASCADE"
            )
            batch.create_unique_constraint("uq_relay_order_segment", ["order_id", "ordinal"])
            batch.create_check_constraint(
                "ck_relay_owner",
                "(order_id IS NULL AND ordinal IS NULL AND job_id IS NOT NULL) OR "
                "(order_id IS NOT NULL AND ordinal >= 0 AND ordinal IS NOT NULL AND job_id IS NULL)",
            )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM post_enhancement_orders LIMIT 1")).first():
        raise RuntimeError("Post-enhancement history exists; refusing destructive downgrade.")
    with op.batch_alter_table("relay_upscale_items") as batch:
        batch.drop_constraint("fk_relay_post_order", type_="foreignkey")
        batch.drop_constraint("uq_relay_order_segment", type_="unique")
        batch.drop_constraint("ck_relay_owner", type_="check")
        batch.drop_column("ordinal")
        batch.drop_column("order_id")
        batch.alter_column("job_id", existing_type=sa.String(36), nullable=False)
    op.drop_table("post_enhancement_orders")
