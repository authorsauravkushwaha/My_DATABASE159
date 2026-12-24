"""application users otp and record ownership

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "app_users",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.String(length=256), nullable=True),
        sa.Column("profile", sa.JSON(), nullable=False),
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("session_version", sa.Integer(), nullable=False),
        sa.Column("last_otp_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("otp_window_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("otp_sent_count", sa.Integer(), nullable=False),
        sa.Column("password_failures", sa.Integer(), nullable=False),
        sa.Column("password_locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "email", name="uq_app_users_project_email"),
        sa.UniqueConstraint("project_id", "id", name="uq_app_users_project_id"),
    )
    with op.batch_alter_table("app_users", schema=None) as batch_op:
        batch_op.create_index("ix_app_users_project_created", ["project_id", "created_at", "id"], unique=False)

    op.create_table(
        "otp_challenges",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("app_user_id", sa.String(length=36), nullable=False),
        sa.Column("purpose", sa.String(length=24), nullable=False),
        sa.Column("code_digest", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["app_user_id"], ["app_users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("app_user_id", "purpose", name="uq_otp_user_purpose"),
    )
    with op.batch_alter_table("collections", schema=None) as batch_op:
        batch_op.add_column(sa.Column("app_users_enabled", sa.Boolean(), server_default=sa.false(), nullable=False))

    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.add_column(sa.Column("app_auth_enabled", sa.Boolean(), server_default=sa.false(), nullable=False))

    with op.batch_alter_table("records", schema=None) as batch_op:
        batch_op.add_column(sa.Column("app_user_id", sa.String(length=36), nullable=True))
        batch_op.create_index(
            "ix_records_app_owner_cursor",
            ["project_id", "collection_id", "app_user_id", "created_at", "id"],
            unique=False,
        )
        batch_op.create_foreign_key(
            "fk_records_app_user", "app_users", ["project_id", "app_user_id"], ["project_id", "id"], ondelete="CASCADE"
        )


def downgrade():
    with op.batch_alter_table("records", schema=None) as batch_op:
        batch_op.drop_constraint("fk_records_app_user", type_="foreignkey")
        batch_op.drop_index("ix_records_app_owner_cursor")
        batch_op.drop_column("app_user_id")

    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.drop_column("app_auth_enabled")

    with op.batch_alter_table("collections", schema=None) as batch_op:
        batch_op.drop_column("app_users_enabled")

    op.drop_table("otp_challenges")
    with op.batch_alter_table("app_users", schema=None) as batch_op:
        batch_op.drop_index("ix_app_users_project_created")

    op.drop_table("app_users")
