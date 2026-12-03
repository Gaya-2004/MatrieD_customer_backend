"""SQLAlchemy ORM models for the Phase 1 multi-tenant foundation."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship
from ..db import Base

_JSON_TYPE = JSONB().with_variant(JSON(), "sqlite")


def _utc_now():
    return datetime.now(timezone.utc)


class Organization(Base):
    __tablename__ = "organizations"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code = Column(String(64), unique=True, nullable=False, index=True)
    name = Column(String(255), nullable=False)
    status = Column(String(20), nullable=False, default="PENDING", index=True)
    suspended_at = Column(DateTime(timezone=True), nullable=True)
    suspended_reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'ACTIVE', 'SUSPENDED', 'INACTIVE')",
            name="chk_organizations_status",
        ),
    )

    branches = relationship("Branch", back_populates="organization")


class Branch(Base):
    __tablename__ = "branches"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False, index=True)
    branch_code = Column(String(64), nullable=False)
    name = Column(String(255), nullable=False)
    address = Column(Text, nullable=True)
    phone = Column(String(32), nullable=True)
    email = Column(String(255), nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    gst_number = Column(String(64), nullable=True)
    fssai_number = Column(String(64), nullable=True)
    timezone = Column(String(64), nullable=False, default="Asia/Kolkata")
    status = Column(String(20), nullable=False, default="ACTIVE", index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (
        UniqueConstraint("tenant_id", "branch_code", name="uq_branches_tenant_branch_code"),
        UniqueConstraint("tenant_id", "id", name="uq_branches_tenant_id"),
        CheckConstraint("status IN ('ACTIVE', 'INACTIVE')", name="chk_branches_status"),
    )

    organization = relationship("Organization", back_populates="branches")


class UserIdentity(Base):
    """Global user identity table (UUID PK) coexisting with legacy `users` during rollout."""
    __tablename__ = "user_identities"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    legacy_user_id = Column(Integer, nullable=True, unique=True, index=True)
    email = Column(String(255), nullable=True, index=True)
    email_verified = Column(Boolean, nullable=False, default=False)
    phone = Column(String(32), nullable=True, index=True)
    phone_verified = Column(Boolean, nullable=False, default=False)
    full_name = Column(String(255), nullable=False)
    password_hash = Column(Text, nullable=True)
    is_super_admin = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)


class Role(Base):
    __tablename__ = "roles"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code = Column(String(64), unique=True, nullable=False)
    name = Column(String(128), nullable=False)
    scope = Column(String(32), nullable=False)  # PLATFORM | ORG | BRANCH
    description = Column(Text, nullable=True)
    is_system = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)


class Permission(Base):
    __tablename__ = "permissions"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    key = Column(String(128), unique=True, nullable=False)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)


class RolePermission(Base):
    __tablename__ = "role_permissions"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    role_id = Column(Uuid(as_uuid=True), ForeignKey("roles.id", ondelete="CASCADE"), nullable=False, index=True)
    permission_id = Column(Uuid(as_uuid=True), ForeignKey("permissions.id", ondelete="CASCADE"), nullable=False, index=True)

    __table_args__ = (
        UniqueConstraint("role_id", "permission_id", name="uq_role_permissions_role_perm"),
    )


class LegacyRoleMapping(Base):
    __tablename__ = "legacy_role_mappings"

    legacy_role = Column(String(64), primary_key=True)
    target_role_id = Column(Uuid(as_uuid=True), ForeignKey("roles.id", ondelete="CASCADE"), nullable=False)
    notes = Column(Text, nullable=True)


class UserMembership(Base):
    __tablename__ = "user_memberships"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid(as_uuid=True), ForeignKey("user_identities.id", ondelete="CASCADE"), nullable=False, index=True)
    tenant_id = Column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False, index=True)
    branch_id = Column(Uuid(as_uuid=True), nullable=True, index=True)
    role_id = Column(Uuid(as_uuid=True), ForeignKey("roles.id"), nullable=False, index=True)
    username = Column(String(128), nullable=True)
    status = Column(String(20), nullable=False, default="ACTIVE")
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "branch_id"],
            ["branches.tenant_id", "branches.id"],
            name="fk_user_memberships_tenant_branch",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'ACTIVE', 'INACTIVE', 'REVOKED')",
            name="chk_user_memberships_status",
        ),
    )


class OrganizationSetting(Base):
    __tablename__ = "organization_settings"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), unique=True, nullable=False)
    business_day_start_hour = Column(Integer, nullable=False, default=0)
    timezone = Column(String(64), nullable=False, default="Asia/Kolkata")
    currency = Column(String(10), nullable=False, default="INR")
    default_tax_rate = Column(Float, nullable=False, default=5.0)
    default_service_charge = Column(Float, nullable=False, default=0.0)
    default_packaging_charge = Column(Float, nullable=False, default=10.0)
    extra_settings = Column(_JSON_TYPE, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)


class BranchSetting(Base):
    __tablename__ = "branch_settings"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Uuid(as_uuid=True), nullable=False, index=True)
    branch_id = Column(Uuid(as_uuid=True), unique=True, nullable=False)
    opening_time = Column(String(16), nullable=True)
    closing_time = Column(String(16), nullable=True)
    order_notifications = Column(Boolean, nullable=False, default=True)
    low_stock_alerts = Column(Boolean, nullable=False, default=True)
    daily_email_reports = Column(Boolean, nullable=False, default=True)
    auto_print_bills = Column(Boolean, nullable=False, default=True)
    print_kot = Column(Boolean, nullable=False, default=False)
    tax_rate = Column(Float, nullable=False, default=5.0)
    service_charge = Column(Float, nullable=False, default=0.0)
    packaging_charge = Column(Float, nullable=False, default=10.0)
    extra_settings = Column(_JSON_TYPE, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "branch_id"],
            ["branches.tenant_id", "branches.id"],
            name="fk_branch_settings_tenant_branch",
            ondelete="RESTRICT",
        ),
    )


class OrganizationBranding(Base):
    """Customer-facing branding only. Staff surfaces always use MaitreD branding."""
    __tablename__ = "organization_branding"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), unique=True, nullable=False)
    restaurant_display_name = Column(String(255), nullable=True)
    logo_url = Column(Text, nullable=True)
    primary_color = Column(String(32), nullable=True)
    secondary_color = Column(String(32), nullable=True)
    accent_color = Column(String(32), nullable=True)
    login_background_url = Column(Text, nullable=True)
    favicon_url = Column(Text, nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)


class OrganizationFeature(Base):
    __tablename__ = "organization_features"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False, index=True)
    feature_key = Column(String(64), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    config = Column(_JSON_TYPE, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (
        UniqueConstraint("tenant_id", "feature_key", name="uq_organization_features_tenant_key"),
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True, index=True)
    branch_id = Column(Uuid(as_uuid=True), nullable=True, index=True)
    actor_user_id = Column(Uuid(as_uuid=True), nullable=True, index=True)
    actor_legacy_user_id = Column(Integer, nullable=True)
    actor_role = Column(String(64), nullable=True)
    action = Column(String(128), nullable=False, index=True)
    resource_type = Column(String(64), nullable=True)
    resource_id = Column(String(128), nullable=True)
    details = Column(_JSON_TYPE, nullable=False, default=dict)
    ip_address = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, index=True)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid(as_uuid=True), ForeignKey("user_identities.id", ondelete="CASCADE"), nullable=False, index=True)
    tenant_id = Column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True, index=True)
    branch_id = Column(Uuid(as_uuid=True), nullable=True)
    membership_id = Column(Uuid(as_uuid=True), ForeignKey("user_memberships.id", ondelete="SET NULL"), nullable=True)
    session_family_id = Column(Uuid(as_uuid=True), nullable=False, index=True)
    refresh_token_hash = Column(String(128), unique=True, nullable=False)
    device_id = Column(String(128), nullable=True)
    ip_address = Column(String(64), nullable=True)
    user_agent = Column(Text, nullable=True)
    is_revoked = Column(Boolean, nullable=False, default=False)
    revoked_reason = Column(String(128), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)


class LegacyMapping(Base):
    __tablename__ = "legacy_mapping"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    legacy_table = Column(String(64), nullable=False, index=True)
    legacy_id = Column(String(64), nullable=False)
    tenant_id = Column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True, index=True)
    branch_id = Column(Uuid(as_uuid=True), nullable=True, index=True)
    new_uuid = Column(Uuid(as_uuid=True), nullable=True)
    migration_status = Column(String(32), nullable=False, default="PENDING", index=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (
        UniqueConstraint("legacy_table", "legacy_id", name="uq_legacy_mapping_table_id"),
        CheckConstraint(
            "migration_status IN ('PENDING', 'MAPPED', 'QUARANTINED', 'SKIPPED')",
            name="chk_legacy_mapping_status",
        ),
    )


class BranchBillCounter(Base):
    __tablename__ = "branch_bill_counters"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Uuid(as_uuid=True), nullable=False)
    branch_id = Column(Uuid(as_uuid=True), nullable=False)
    business_date = Column(Date, nullable=False)
    last_bill_no = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (
        UniqueConstraint("tenant_id", "branch_id", "business_date", name="uq_branch_bill_counters_date"),
        ForeignKeyConstraint(
            ["tenant_id", "branch_id"],
            ["branches.tenant_id", "branches.id"],
            name="fk_branch_bill_counters_tenant_branch",
            ondelete="RESTRICT",
        ),
    )


class BranchTakeawayToken(Base):
    __tablename__ = "branch_takeaway_tokens"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Uuid(as_uuid=True), nullable=False)
    branch_id = Column(Uuid(as_uuid=True), nullable=False)
    business_date = Column(Date, nullable=False)
    last_token_no = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (
        UniqueConstraint("tenant_id", "branch_id", "business_date", name="uq_branch_takeaway_tokens_date"),
        ForeignKeyConstraint(
            ["tenant_id", "branch_id"],
            ["branches.tenant_id", "branches.id"],
            name="fk_branch_takeaway_tokens_tenant_branch",
            ondelete="RESTRICT",
        ),
    )
