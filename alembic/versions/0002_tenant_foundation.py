"""Phase 1: Multi-tenant foundation (additive tables, role/permission seeds, nullable ownership columns).

Revision ID: 0002_tenant_foundation
Revises: 0001_baseline
Create Date: 2026-12-03

NOTES FOR PHASE 1:
- Purely additive and reversible. No columns or tables dropped; no NOT NULL on existing tables yet.
- `user_identities` is the new UUID-PK global identity table; legacy `users` (BIGINT PK) remains
  untouched until Phase 2/5 cutover so existing auth and settings FKs stay unbroken.
- PostgreSQL RLS is NOT enabled here (deferred to Phase 7 after Phase 5 backfill & validation).
- Non-owner runtime DB role DDL (apply manually as schema owner during Phase 7 RLS cutover):
    CREATE ROLE maitred_app_runtime LOGIN PASSWORD '<strong-secret>'
      NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    GRANT USAGE ON SCHEMA public TO maitred_app_runtime;
    -- Grant DML on all business/tenant tables EXCLUDING alembic_version and audit_logs UPDATE/DELETE:
    DO $$
    DECLARE tbl text;
    BEGIN
      FOR tbl IN
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'public' AND tablename NOT IN ('alembic_version', 'audit_logs')
      LOOP
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.%I TO maitred_app_runtime', tbl);
      END LOOP;
    END $$;
    GRANT SELECT, INSERT ON TABLE public.audit_logs TO maitred_app_runtime;
    REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_logs FROM maitred_app_runtime;
    REVOKE ALL ON TABLE public.alembic_version FROM maitred_app_runtime;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO maitred_app_runtime;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
      GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO maitred_app_runtime;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
      GRANT USAGE, SELECT ON SEQUENCES TO maitred_app_runtime;
"""
from typing import Sequence, Union
import uuid
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_tenant_foundation"
down_revision: Union[str, None] = "0001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON_TYPE = postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite")

# Tables receiving BOTH nullable tenant_id and branch_id (+ indexes)
TENANT_AND_BRANCH_TABLES = [
    "tables",
    "menu_categories",
    "menu_items",
    "catering_order_menu",
    "orders",
    "order_items",
    "dine_in_sessions",
    "kot_tickets",
    "payments",
    "inventory_items",
    "recipe_ingredients",
    "menu_item_ingredients",
    "catering_sessions",
    "catering_session_addons",
    "catering_session_customizations",
    "catering_orders",
    "catering_order_addons",
    "catering_order_customizations",
    "catering_payments",
    "delivery_assignments",
    "delivery_status_history",
    "rider_locations",
    "delivery_addresses",
    "restaurant_settings",
]

# Org-scoped tables receiving nullable tenant_id (+ index)
TENANT_ONLY_TABLES = [
    "delivery_partners",
    "loyalty_transactions",
    "customer_favorites",
]


def _seed_uuid(namespace_key: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_DNS, f"maitred.seed.{namespace_key}")


def upgrade() -> None:
    # 1. organizations
    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default=sa.text("'PENDING'")),
        sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("suspended_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("code", name="uq_organizations_code"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'ACTIVE', 'SUSPENDED', 'INACTIVE')",
            name="chk_organizations_status",
        ),
    )
    op.create_index("ix_organizations_status", "organizations", ["status"])

    # 2. branches
    op.create_table(
        "branches",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("branch_code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("gst_number", sa.String(length=64), nullable=True),
        sa.Column("fssai_number", sa.String(length=64), nullable=True),
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default=sa.text("'Asia/Kolkata'")),
        sa.Column("status", sa.String(length=20), nullable=False, server_default=sa.text("'ACTIVE'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("tenant_id", "branch_code", name="uq_branches_tenant_branch_code"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_branches_tenant_id"),
        sa.CheckConstraint("status IN ('ACTIVE', 'INACTIVE')", name="chk_branches_status"),
    )
    op.create_index("ix_branches_tenant_id", "branches", ["tenant_id"])
    op.create_index("ix_branches_status", "branches", ["status"])

    # 3. user_identities (global UUID identities)
    op.create_table(
        "user_identities",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("legacy_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("phone_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("full_name", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("is_super_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("legacy_user_id", name="uq_user_identities_legacy_user_id"),
    )
    op.create_index("ix_user_identities_email", "user_identities", ["email"])
    op.create_index("ix_user_identities_phone", "user_identities", ["phone"])
    op.create_index(
        "uq_user_identities_verified_email",
        "user_identities",
        [sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL AND email_verified = true"),
        sqlite_where=sa.text("email IS NOT NULL AND email_verified = 1"),
    )
    op.create_index(
        "uq_user_identities_verified_phone",
        "user_identities",
        ["phone"],
        unique=True,
        postgresql_where=sa.text("phone IS NOT NULL AND phone_verified = true"),
        sqlite_where=sa.text("phone IS NOT NULL AND phone_verified = 1"),
    )

    # 4. roles, permissions, role_permissions, legacy_role_mappings
    op.create_table(
        "roles",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("code", name="uq_roles_code"),
        sa.CheckConstraint("scope IN ('PLATFORM', 'ORG', 'BRANCH')", name="chk_roles_scope"),
    )

    op.create_table(
        "permissions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("key", name="uq_permissions_key"),
    )

    op.create_table(
        "role_permissions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("role_id", sa.Uuid(as_uuid=True), sa.ForeignKey("roles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("permission_id", sa.Uuid(as_uuid=True), sa.ForeignKey("permissions.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("role_id", "permission_id", name="uq_role_permissions_role_perm"),
    )
    op.create_index("ix_role_permissions_role_id", "role_permissions", ["role_id"])
    op.create_index("ix_role_permissions_permission_id", "role_permissions", ["permission_id"])

    op.create_table(
        "legacy_role_mappings",
        sa.Column("legacy_role", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("target_role_id", sa.Uuid(as_uuid=True), sa.ForeignKey("roles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
    )

    # 5. user_memberships (composite FK + partial unique indexes)
    op.create_table(
        "user_memberships",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), sa.ForeignKey("user_identities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("branch_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("role_id", sa.Uuid(as_uuid=True), sa.ForeignKey("roles.id"), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default=sa.text("'ACTIVE'")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.ForeignKeyConstraint(
            ["tenant_id", "branch_id"],
            ["branches.tenant_id", "branches.id"],
            name="fk_user_memberships_tenant_branch",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'ACTIVE', 'INACTIVE', 'REVOKED')",
            name="chk_user_memberships_status",
        ),
    )
    op.create_index("ix_user_memberships_user_id", "user_memberships", ["user_id"])
    op.create_index("ix_user_memberships_tenant_id", "user_memberships", ["tenant_id"])
    op.create_index("ix_user_memberships_branch_id", "user_memberships", ["branch_id"])
    op.create_index("ix_user_memberships_role_id", "user_memberships", ["role_id"])
    op.create_index(
        "uq_user_memberships_active_branch",
        "user_memberships",
        ["user_id", "tenant_id", "branch_id"],
        unique=True,
        postgresql_where=sa.text("is_active = true AND branch_id IS NOT NULL"),
        sqlite_where=sa.text("is_active = 1 AND branch_id IS NOT NULL"),
    )
    op.create_index(
        "uq_user_memberships_active_org",
        "user_memberships",
        ["user_id", "tenant_id"],
        unique=True,
        postgresql_where=sa.text("is_active = true AND branch_id IS NULL"),
        sqlite_where=sa.text("is_active = 1 AND branch_id IS NULL"),
    )
    op.create_index(
        "uq_user_memberships_active_tenant_username",
        "user_memberships",
        ["tenant_id", sa.text("lower(username)")],
        unique=True,
        postgresql_where=sa.text("is_active = true AND username IS NOT NULL"),
        sqlite_where=sa.text("is_active = 1 AND username IS NOT NULL"),
    )

    # 6. organization_settings, branch_settings, organization_branding, organization_features
    op.create_table(
        "organization_settings",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("business_day_start_hour", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default=sa.text("'Asia/Kolkata'")),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default=sa.text("'INR'")),
        sa.Column("default_tax_rate", sa.Float(), nullable=False, server_default=sa.text("5.0")),
        sa.Column("default_service_charge", sa.Float(), nullable=False, server_default=sa.text("0.0")),
        sa.Column("default_packaging_charge", sa.Float(), nullable=False, server_default=sa.text("10.0")),
        sa.Column("extra_settings", _JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("tenant_id", name="uq_organization_settings_tenant_id"),
    )

    op.create_table(
        "branch_settings",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("branch_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("opening_time", sa.String(length=16), nullable=True),
        sa.Column("closing_time", sa.String(length=16), nullable=True),
        sa.Column("order_notifications", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("low_stock_alerts", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("daily_email_reports", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("auto_print_bills", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("print_kot", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("tax_rate", sa.Float(), nullable=False, server_default=sa.text("5.0")),
        sa.Column("service_charge", sa.Float(), nullable=False, server_default=sa.text("0.0")),
        sa.Column("packaging_charge", sa.Float(), nullable=False, server_default=sa.text("10.0")),
        sa.Column("extra_settings", _JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("branch_id", name="uq_branch_settings_branch_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "branch_id"],
            ["branches.tenant_id", "branches.id"],
            name="fk_branch_settings_tenant_branch",
            ondelete="RESTRICT",
        ),
    )
    op.create_index("ix_branch_settings_tenant_id", "branch_settings", ["tenant_id"])

    # Customer-facing branding only; no branding_mode column.
    op.create_table(
        "organization_branding",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("restaurant_display_name", sa.String(length=255), nullable=True),
        sa.Column("logo_url", sa.Text(), nullable=True),
        sa.Column("primary_color", sa.String(length=32), nullable=True),
        sa.Column("secondary_color", sa.String(length=32), nullable=True),
        sa.Column("accent_color", sa.String(length=32), nullable=True),
        sa.Column("login_background_url", sa.Text(), nullable=True),
        sa.Column("favicon_url", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("tenant_id", name="uq_organization_branding_tenant_id"),
    )

    op.create_table(
        "organization_features",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("feature_key", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("config", _JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("tenant_id", "feature_key", name="uq_organization_features_tenant_key"),
    )
    op.create_index("ix_organization_features_tenant_id", "organization_features", ["tenant_id"])

    # 7. audit_logs, user_sessions, legacy_mapping
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("branch_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("actor_legacy_user_id", sa.Integer(), nullable=True),
        sa.Column("actor_role", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=128), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=True),
        sa.Column("resource_id", sa.String(length=128), nullable=True),
        sa.Column("details", _JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
    )
    op.create_index("ix_audit_logs_tenant_id", "audit_logs", ["tenant_id"])
    op.create_index("ix_audit_logs_branch_id", "audit_logs", ["branch_id"])
    op.create_index("ix_audit_logs_actor_user_id", "audit_logs", ["actor_user_id"])
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])

    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), sa.ForeignKey("user_identities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("branch_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("membership_id", sa.Uuid(as_uuid=True), sa.ForeignKey("user_memberships.id", ondelete="SET NULL"), nullable=True),
        sa.Column("session_family_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("refresh_token_hash", sa.String(length=128), nullable=False),
        sa.Column("device_id", sa.String(length=128), nullable=True),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("is_revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("revoked_reason", sa.String(length=128), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("refresh_token_hash", name="uq_user_sessions_refresh_token_hash"),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_index("ix_user_sessions_tenant_id", "user_sessions", ["tenant_id"])
    op.create_index("ix_user_sessions_family_id", "user_sessions", ["session_family_id"])

    op.create_table(
        "legacy_mapping",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("legacy_table", sa.String(length=64), nullable=False),
        sa.Column("legacy_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("branch_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("new_uuid", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("migration_status", sa.String(length=32), nullable=False, server_default=sa.text("'PENDING'")),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("legacy_table", "legacy_id", name="uq_legacy_mapping_table_id"),
        sa.CheckConstraint(
            "migration_status IN ('PENDING', 'MAPPED', 'QUARANTINED', 'SKIPPED')",
            name="chk_legacy_mapping_status",
        ),
    )
    op.create_index("ix_legacy_mapping_legacy_table", "legacy_mapping", ["legacy_table"])
    op.create_index("ix_legacy_mapping_tenant_id", "legacy_mapping", ["tenant_id"])
    op.create_index("ix_legacy_mapping_branch_id", "legacy_mapping", ["branch_id"])
    op.create_index("ix_legacy_mapping_status", "legacy_mapping", ["migration_status"])

    # 8. Branch-scoped atomic bill & takeaway KOT token counters
    op.create_table(
        "branch_bill_counters",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("branch_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("last_bill_no", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("tenant_id", "branch_id", "business_date", name="uq_branch_bill_counters_date"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "branch_id"],
            ["branches.tenant_id", "branches.id"],
            name="fk_branch_bill_counters_tenant_branch",
            ondelete="RESTRICT",
        ),
    )

    op.create_table(
        "branch_takeaway_tokens",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("branch_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("last_token_no", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("tenant_id", "branch_id", "business_date", name="uq_branch_takeaway_tokens_date"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "branch_id"],
            ["branches.tenant_id", "branches.id"],
            name="fk_branch_takeaway_tokens_tenant_branch",
            ondelete="RESTRICT",
        ),
    )

    # 9. Add nullable tenant_id / branch_id (+ indexes) to existing business tables
    for tbl in TENANT_AND_BRANCH_TABLES:
        op.add_column(tbl, sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=True))
        op.add_column(tbl, sa.Column("branch_id", sa.Uuid(as_uuid=True), nullable=True))
        op.create_index(f"ix_{tbl}_tenant_id", tbl, ["tenant_id"])
        op.create_index(f"ix_{tbl}_branch_id", tbl, ["branch_id"])

    for tbl in TENANT_ONLY_TABLES:
        op.add_column(tbl, sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=True))
        op.create_index(f"ix_{tbl}_tenant_id", tbl, ["tenant_id"])

    # Additive operational columns on orders and kot_tickets (nullable, zero-impact)
    op.add_column(
        "orders",
        sa.Column("legacy_incomplete", sa.Boolean(), nullable=True, server_default=sa.false()),
    )
    op.add_column("orders", sa.Column("business_date", sa.Date(), nullable=True))
    op.add_column("orders", sa.Column("takeaway_token", sa.Integer(), nullable=True))
    op.create_index("ix_orders_business_date", "orders", ["business_date"])

    op.add_column("kot_tickets", sa.Column("business_date", sa.Date(), nullable=True))
    op.add_column("kot_tickets", sa.Column("takeaway_token", sa.Integer(), nullable=True))

    # 10. Seed system roles, permission keys, role->permission maps, and legacy role mappings
    now = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)

    roles_table = sa.table(
        "roles",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("code", sa.String),
        sa.column("name", sa.String),
        sa.column("scope", sa.String),
        sa.column("description", sa.Text),
        sa.column("is_system", sa.Boolean),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    role_defs = [
        ("SUPER_ADMIN", "Super Admin", "PLATFORM", "MaitreD platform administrator"),
        ("OWNER", "Owner", "ORG", "Restaurant organization owner (all branches in org)"),
        ("BRANCH_MANAGER", "Branch Manager", "BRANCH", "Assigned branch(es) manager"),
        ("CASHIER", "Cashier", "BRANCH", "Assigned branch(es) POS cashier"),
        ("KITCHEN", "Kitchen Staff", "BRANCH", "Assigned branch(es) KDS/kitchen operator"),
        ("WAITER", "Waiter", "BRANCH", "Single-branch dining floor waiter"),
        ("KDS_TERMINAL", "KDS Terminal", "BRANCH", "Device-bound KDS display terminal"),
    ]
    role_ids = {code: _seed_uuid(f"role.{code}") for code, *_ in role_defs}
    op.bulk_insert(
        roles_table,
        [
            {
                "id": role_ids[code],
                "code": code,
                "name": name,
                "scope": scope,
                "description": desc,
                "is_system": True,
                "created_at": now,
            }
            for code, name, scope, desc in role_defs
        ],
    )

    permissions_table = sa.table(
        "permissions",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("key", sa.String),
        sa.column("description", sa.Text),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    perm_defs = [
        ("orders.read", "View orders"),
        ("orders.create", "Create POS/dine-in/takeaway orders"),
        ("orders.update_status", "Update order preparation/serving status"),
        ("orders.cancel", "Cancel orders or order items"),
        ("orders.sync", "Replay offline POS orders"),
        ("bills.read", "View bills and receipts"),
        ("bills.generate", "Generate backend bill numbers"),
        ("bills.settle", "Settle order and session payments"),
        ("bills.refund", "Issue bill refunds"),
        ("sales.read", "View branch sales reports"),
        ("sales.read_consolidated", "View org-wide consolidated sales reports"),
        ("sales.export", "Export financial/sales data"),
        ("menu.read", "View branch menu categories and items"),
        ("menu.manage", "Create/update/copy/delete branch menu"),
        ("tables.read", "View branch tables"),
        ("tables.manage", "Manage branch tables and occupancy"),
        ("inventory.manage", "Manage branch inventory and recipes"),
        ("catering.manage", "Manage catering menus and orders"),
        ("kds.view", "View live KDS orders and history"),
        ("kds.manage", "Update KDS order/item status"),
        ("delivery.manage", "Assign and manage delivery orders"),
        ("staff.manage", "Manage staff memberships and branch assignments"),
        ("branches.manage", "Create/update branches and branch settings"),
        ("organization.settings.manage", "Manage organization settings"),
        ("organization.branding.manage", "Manage customer-facing organization branding"),
        ("audit.read", "View organization audit logs"),
    ]
    perm_ids = {key: _seed_uuid(f"perm.{key}") for key, _ in perm_defs}
    op.bulk_insert(
        permissions_table,
        [
            {
                "id": perm_ids[key],
                "key": key,
                "description": desc,
                "created_at": now,
            }
            for key, desc in perm_defs
        ],
    )

    role_perm_map = {
        "SUPER_ADMIN": [k for k, _ in perm_defs],
        "OWNER": [k for k, _ in perm_defs],
        "BRANCH_MANAGER": [
            "orders.read", "orders.create", "orders.update_status", "orders.cancel", "orders.sync",
            "bills.read", "bills.generate", "bills.settle", "bills.refund",
            "sales.read", "sales.export",
            "menu.read", "menu.manage",
            "tables.read", "tables.manage",
            "inventory.manage", "catering.manage",
            "kds.view", "kds.manage",
            "delivery.manage", "staff.manage",
        ],
        "CASHIER": [
            "orders.read", "orders.create", "orders.sync",
            "bills.read", "bills.generate", "bills.settle",
            "sales.read", "menu.read", "tables.read",
            "catering.manage", "kds.view",
        ],
        "KITCHEN": [
            "orders.read", "orders.update_status", "menu.read", "kds.view", "kds.manage",
        ],
        "WAITER": [
            "orders.read", "orders.create", "menu.read", "tables.read", "tables.manage", "bills.read",
        ],
        "KDS_TERMINAL": [
            "orders.read", "orders.update_status", "kds.view", "kds.manage",
        ],
    }

    role_permissions_table = sa.table(
        "role_permissions",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("role_id", sa.Uuid(as_uuid=True)),
        sa.column("permission_id", sa.Uuid(as_uuid=True)),
    )
    rp_rows = []
    for role_code, keys in role_perm_map.items():
        for perm_key in keys:
            rp_rows.append(
                {
                    "id": _seed_uuid(f"rp.{role_code}.{perm_key}"),
                    "role_id": role_ids[role_code],
                    "permission_id": perm_ids[perm_key],
                }
            )
    op.bulk_insert(role_permissions_table, rp_rows)

    legacy_role_mappings_table = sa.table(
        "legacy_role_mappings",
        sa.column("legacy_role", sa.String),
        sa.column("target_role_id", sa.Uuid(as_uuid=True)),
        sa.column("notes", sa.Text),
    )
    op.bulk_insert(
        legacy_role_mappings_table,
        [
            {
                "legacy_role": "SUPER_ADMIN",
                "target_role_id": role_ids["SUPER_ADMIN"],
                "notes": "Platform-level MaitreD Super Admin (must have restaurant_id IS NULL).",
            },
            {
                "legacy_role": "HOTEL_ADMIN",
                "target_role_id": role_ids["BRANCH_MANAGER"],
                "notes": "Branch-scoped manager; Owner promotion requires explicit Phase 4/5 action.",
            },
            {
                "legacy_role": "MANAGER",
                "target_role_id": role_ids["BRANCH_MANAGER"],
                "notes": "Branch-scoped manager.",
            },
            {
                "legacy_role": "ADMIN",
                "target_role_id": role_ids["BRANCH_MANAGER"],
                "notes": "Explicitly NOT Super Admin; mapped to branch-scoped manager.",
            },
            {
                "legacy_role": "CASHIER",
                "target_role_id": role_ids["CASHIER"],
                "notes": "Branch-scoped cashier.",
            },
            {
                "legacy_role": "WAITER",
                "target_role_id": role_ids["WAITER"],
                "notes": "Single-branch waiter.",
            },
            {
                "legacy_role": "KDS_TERMINAL",
                "target_role_id": role_ids["KDS_TERMINAL"],
                "notes": "Device-bound, branch-bound KDS display.",
            },
        ],
    )


def downgrade() -> None:
    op.drop_column("kot_tickets", "takeaway_token")
    op.drop_column("kot_tickets", "business_date")

    op.drop_index("ix_orders_business_date", table_name="orders")
    op.drop_column("orders", "takeaway_token")
    op.drop_column("orders", "business_date")
    op.drop_column("orders", "legacy_incomplete")

    for tbl in reversed(TENANT_ONLY_TABLES):
        op.drop_index(f"ix_{tbl}_tenant_id", table_name=tbl)
        op.drop_column(tbl, "tenant_id")

    for tbl in reversed(TENANT_AND_BRANCH_TABLES):
        op.drop_index(f"ix_{tbl}_branch_id", table_name=tbl)
        op.drop_index(f"ix_{tbl}_tenant_id", table_name=tbl)
        op.drop_column(tbl, "branch_id")
        op.drop_column(tbl, "tenant_id")

    op.drop_table("branch_takeaway_tokens")
    op.drop_table("branch_bill_counters")

    op.drop_index("ix_legacy_mapping_status", table_name="legacy_mapping")
    op.drop_index("ix_legacy_mapping_branch_id", table_name="legacy_mapping")
    op.drop_index("ix_legacy_mapping_tenant_id", table_name="legacy_mapping")
    op.drop_index("ix_legacy_mapping_legacy_table", table_name="legacy_mapping")
    op.drop_table("legacy_mapping")

    op.drop_index("ix_user_sessions_family_id", table_name="user_sessions")
    op.drop_index("ix_user_sessions_tenant_id", table_name="user_sessions")
    op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")
    op.drop_table("user_sessions")

    op.drop_index("ix_audit_logs_created_at", table_name="audit_logs")
    op.drop_index("ix_audit_logs_action", table_name="audit_logs")
    op.drop_index("ix_audit_logs_actor_user_id", table_name="audit_logs")
    op.drop_index("ix_audit_logs_branch_id", table_name="audit_logs")
    op.drop_index("ix_audit_logs_tenant_id", table_name="audit_logs")
    op.drop_table("audit_logs")

    op.drop_index("ix_organization_features_tenant_id", table_name="organization_features")
    op.drop_table("organization_features")
    op.drop_table("organization_branding")

    op.drop_index("ix_branch_settings_tenant_id", table_name="branch_settings")
    op.drop_table("branch_settings")
    op.drop_table("organization_settings")

    op.drop_index("uq_user_memberships_active_tenant_username", table_name="user_memberships")
    op.drop_index("uq_user_memberships_active_org", table_name="user_memberships")
    op.drop_index("uq_user_memberships_active_branch", table_name="user_memberships")
    op.drop_index("ix_user_memberships_role_id", table_name="user_memberships")
    op.drop_index("ix_user_memberships_branch_id", table_name="user_memberships")
    op.drop_index("ix_user_memberships_tenant_id", table_name="user_memberships")
    op.drop_index("ix_user_memberships_user_id", table_name="user_memberships")
    op.drop_table("user_memberships")

    op.drop_table("legacy_role_mappings")
    op.drop_index("ix_role_permissions_permission_id", table_name="role_permissions")
    op.drop_index("ix_role_permissions_role_id", table_name="role_permissions")
    op.drop_table("role_permissions")
    op.drop_table("permissions")
    op.drop_table("roles")

    op.drop_index("uq_user_identities_verified_phone", table_name="user_identities")
    op.drop_index("uq_user_identities_verified_email", table_name="user_identities")
    op.drop_index("ix_user_identities_phone", table_name="user_identities")
    op.drop_index("ix_user_identities_email", table_name="user_identities")
    op.drop_table("user_identities")

    op.drop_index("ix_branches_status", table_name="branches")
    op.drop_index("ix_branches_tenant_id", table_name="branches")
    op.drop_table("branches")

    op.drop_index("ix_organizations_status", table_name="organizations")
    op.drop_table("organizations")
