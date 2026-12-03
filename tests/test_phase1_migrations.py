"""
Phase 1 Migration Tests:
Creates an isolated local SQLite DB with the baseline 39 tables, stamps 0001_baseline,
runs `alembic upgrade head`, verifies all tenant foundation tables/constraints/seeds/columns,
and verifies `alembic downgrade 0001_baseline` is cleanly reversible.
"""
import os
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import app as _app_pkg  # noqa: E402

_TMP_DB = os.path.join(tempfile.gettempdir(), f"maitred_phase1_{uuid.uuid4().hex}.db")
_TMP_URL = f"sqlite:///{_TMP_DB.replace(os.sep, '/')}"
os.environ["DATABASE_URL"] = _TMP_URL
os.environ["ALEMBIC_DATABASE_URL"] = _TMP_URL
os.environ["SKIP_AUTO_MIGRATION"] = "true"
os.environ["SKIP_DEFAULT_SEEDING"] = "true"
os.environ["ENVIRONMENT"] = "test"
os.environ["APP_ENV"] = "test"

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError


def _create_baseline_tables(engine):
    """Create the 39 pre-Phase-1 tables (ORM models + DB-only tables) on local SQLite."""
    from app.db import Base
    import app.models.restaurant  # noqa: F401
    import app.models.user  # noqa: F401
    import app.models.menu  # noqa: F401
    import app.models.table  # noqa: F401
    import app.models.dine_in_session  # noqa: F401
    import app.models.order  # noqa: F401
    import app.models.inventory  # noqa: F401
    import app.models.recipe  # noqa: F401
    import app.models.catering  # noqa: F401
    import app.models.customer  # noqa: F401
    import app.models.delivery  # noqa: F401

    # Create only the pre-Phase-1 tables (exclude Phase 1 tenant tables from Base.metadata)
    phase1_tables = {
        "organizations", "branches", "user_identities", "roles", "permissions",
        "role_permissions", "legacy_role_mappings", "user_memberships",
        "organization_settings", "branch_settings", "organization_branding",
        "organization_features", "audit_logs", "user_sessions", "legacy_mapping",
        "branch_bill_counters", "branch_takeaway_tokens",
    }
    pre_tables = [t for name, t in Base.metadata.tables.items() if name not in phase1_tables]
    Base.metadata.create_all(bind=engine, tables=pre_tables)

    # Create the DB-only tables that existed in live Postgres outside ORM models
    with engine.begin() as conn:
        for ddl in [
            "CREATE TABLE IF NOT EXISTS kot_tickets (id INTEGER PRIMARY KEY, order_id INTEGER, status VARCHAR, printed_at TIMESTAMP)",
            "CREATE TABLE IF NOT EXISTS payments (id INTEGER PRIMARY KEY, order_id INTEGER, amount NUMERIC(10,2), payment_method VARCHAR, status VARCHAR, transaction_id VARCHAR, created_at TIMESTAMP)",
            "CREATE TABLE IF NOT EXISTS restaurant_settings (id INTEGER PRIMARY KEY, restaurant_id INTEGER, key VARCHAR, value TEXT, updated_by INTEGER, updated_at TIMESTAMP)",
            "CREATE TABLE IF NOT EXISTS system_settings (id INTEGER PRIMARY KEY, key VARCHAR UNIQUE, value TEXT, description TEXT, updated_by INTEGER, updated_at TIMESTAMP)",
            "CREATE TABLE IF NOT EXISTS customer_profiles (id INTEGER PRIMARY KEY, name VARCHAR, phone VARCHAR, email VARCHAR)",
            "CREATE TABLE IF NOT EXISTS delivery_addresses (id INTEGER PRIMARY KEY, restaurant_id INTEGER, name VARCHAR, phone VARCHAR, address_line VARCHAR, city VARCHAR, pincode VARCHAR)",
            "CREATE TABLE IF NOT EXISTS menu_item_ingredients (id INTEGER PRIMARY KEY, menu_item_id INTEGER, inventory_item_id INTEGER, quantity_required NUMERIC(10,2))",
            "CREATE TABLE IF NOT EXISTS rider_bank_accounts (id INTEGER PRIMARY KEY, rider_id INTEGER, account_holder_name VARCHAR, account_number VARCHAR)",
            "CREATE TABLE IF NOT EXISTS vehicle_info (id INTEGER PRIMARY KEY, rider_id INTEGER, vehicle_type VARCHAR)",
        ]:
            conn.execute(text(ddl))


@pytest.fixture(scope="module")
def migrated_engine():
    eng = create_engine(_TMP_URL)
    _create_baseline_tables(eng)
    cfg = Config(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "alembic.ini")))
    cfg.set_main_option("sqlalchemy.url", _TMP_URL)
    command.stamp(cfg, "0001_baseline")
    command.upgrade(cfg, "head")
    yield eng, cfg
    eng.dispose()
    if os.path.exists(_TMP_DB):
        try:
            os.remove(_TMP_DB)
        except OSError:
            pass


def test_phase1_tables_and_seeded_rbac(migrated_engine):
    eng, _ = migrated_engine
    insp = inspect(eng)
    tables = set(insp.get_table_names())

    expected_new = {
        "organizations", "branches", "user_identities", "roles", "permissions",
        "role_permissions", "legacy_role_mappings", "user_memberships",
        "organization_settings", "branch_settings", "organization_branding",
        "organization_features", "audit_logs", "user_sessions", "legacy_mapping",
        "branch_bill_counters", "branch_takeaway_tokens",
    }
    assert expected_new.issubset(tables)

    # Branding must NOT have branding_mode
    branding_cols = {c["name"] for c in insp.get_columns("organization_branding")}
    assert "branding_mode" not in branding_cols
    assert {
        "tenant_id", "restaurant_display_name", "logo_url", "primary_color",
        "secondary_color", "accent_color", "login_background_url", "favicon_url", "updated_at"
    }.issubset(branding_cols)

    with eng.connect() as conn:
        role_codes = {r[0] for r in conn.execute(text("SELECT code FROM roles")).fetchall()}
        assert {"SUPER_ADMIN", "OWNER", "BRANCH_MANAGER", "CASHIER", "KITCHEN", "WAITER", "KDS_TERMINAL"}.issubset(role_codes)

        perm_keys = {r[0] for r in conn.execute(text("SELECT key FROM permissions")).fetchall()}
        assert {"orders.create", "bills.generate", "sales.read", "menu.manage", "staff.manage", "branches.manage", "organization.settings.manage"}.issubset(perm_keys)

        # Legacy ADMIN explicitly mapped to BRANCH_MANAGER (not SUPER_ADMIN)
        admin_map = conn.execute(text("""
            SELECT r.code FROM legacy_role_mappings m JOIN roles r ON r.id = m.target_role_id
            WHERE m.legacy_role = 'ADMIN'
        """)).scalar()
        assert admin_map == "BRANCH_MANAGER"


def test_nullable_ownership_columns_added(migrated_engine):
    eng, _ = migrated_engine
    insp = inspect(eng)

    for tbl in ["orders", "order_items", "menu_items", "menu_categories", "tables", "inventory_items", "kot_tickets", "payments"]:
        cols = {c["name"]: c for c in insp.get_columns(tbl)}
        assert "tenant_id" in cols and cols["tenant_id"]["nullable"] is True
        assert "branch_id" in cols and cols["branch_id"]["nullable"] is True

    for tbl in ["delivery_partners", "loyalty_transactions", "customer_favorites"]:
        cols = {c["name"]: c for c in insp.get_columns(tbl)}
        assert "tenant_id" in cols and cols["tenant_id"]["nullable"] is True

    order_cols = {c["name"] for c in insp.get_columns("orders")}
    assert {"legacy_incomplete", "business_date", "takeaway_token"}.issubset(order_cols)


def test_composite_fk_and_partial_unique_membership(migrated_engine):
    eng, _ = migrated_engine
    org1 = uuid.uuid4().hex
    org2 = uuid.uuid4().hex
    b1 = uuid.uuid4().hex
    b2 = uuid.uuid4().hex
    u1 = uuid.uuid4().hex

    with eng.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys = ON"))
        role_id = conn.execute(text("SELECT id FROM roles WHERE code = 'CASHIER'")).scalar()
        conn.execute(text("INSERT INTO organizations (id, code, name, status) VALUES (:id, 'org1', 'Org One', 'ACTIVE')"), {"id": org1})
        conn.execute(text("INSERT INTO organizations (id, code, name, status) VALUES (:id, 'org2', 'Org Two', 'ACTIVE')"), {"id": org2})
        conn.execute(text("INSERT INTO branches (id, tenant_id, branch_code, name) VALUES (:id, :tid, 'b1', 'Branch 1')"), {"id": b1, "tid": org1})
        conn.execute(text("INSERT INTO branches (id, tenant_id, branch_code, name) VALUES (:id, :tid, 'b2', 'Branch 2')"), {"id": b2, "tid": org2})
        conn.execute(text("INSERT INTO user_identities (id, full_name) VALUES (:id, 'User One')"), {"id": u1})

        # Cross-tenant (org1, branch b2) must fail composite FK
        with pytest.raises(IntegrityError):
            conn.execute(text(
                "INSERT INTO user_memberships (id, user_id, tenant_id, branch_id, role_id, is_active) "
                "VALUES (:id, :uid, :tid, :bid, :rid, 1)"
            ), {"id": uuid.uuid4().hex, "uid": u1, "tid": org1, "bid": b2, "rid": role_id})

    # Valid membership + duplicate active membership rejected by partial unique index
    with eng.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys = ON"))
        role_id = conn.execute(text("SELECT id FROM roles WHERE code = 'CASHIER'")).scalar()
        conn.execute(text(
            "INSERT INTO user_memberships (id, user_id, tenant_id, branch_id, role_id, username, is_active) "
            "VALUES (:id, :uid, :tid, :bid, :rid, 'cashier1', 1)"
        ), {"id": uuid.uuid4().hex, "uid": u1, "tid": org1, "bid": b1, "rid": role_id})

        with pytest.raises(IntegrityError):
            conn.execute(text(
                "INSERT INTO user_memberships (id, user_id, tenant_id, branch_id, role_id, username, is_active) "
                "VALUES (:id, :uid, :tid, :bid, :rid, 'cashier1_dup', 1)"
            ), {"id": uuid.uuid4().hex, "uid": u1, "tid": org1, "bid": b1, "rid": role_id})


def test_phase1_downgrade_reversible(migrated_engine):
    eng, cfg = migrated_engine
    command.downgrade(cfg, "0001_baseline")
    insp = inspect(eng)
    tables = set(insp.get_table_names())
    assert "organizations" not in tables
    assert "user_memberships" not in tables
    assert "orders" in tables
    order_cols = {c["name"] for c in insp.get_columns("orders")}
    assert "tenant_id" not in order_cols
    assert "branch_id" not in order_cols
    # Re-upgrade so module ends cleanly
    command.upgrade(cfg, "head")


def test_postgres_ddl_uses_timestamptz_and_restrict_fks():
    import io, re
    buf = io.StringIO()
    cfg = Config(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "alembic.ini")))
    cfg.set_main_option("sqlalchemy.url", "postgresql+psycopg2://localhost/maitred_dev")
    cfg.print_stdout = lambda text, *args, **kwargs: buf.write(str(text) + "\n")
    # Capture stdout emitted by alembic --sql offline mode
    from contextlib import redirect_stdout
    with redirect_stdout(buf):
        command.upgrade(cfg, "head", sql=True)
    sql = buf.getvalue()

    assert "TIMESTAMP WITH TIME ZONE" in sql
    # Ensure no naive TIMESTAMP WITHOUT TIME ZONE was introduced in 0002 tables
    assert "TIMESTAMP WITHOUT TIME ZONE" not in sql
    # Ensure NO FK referencing organizations or branches uses ON DELETE CASCADE
    org_branch_cascades = re.findall(
        r"REFERENCES (?:organizations|branches)[^;,\n]*ON DELETE CASCADE",
        sql,
        flags=re.IGNORECASE,
    )
    assert org_branch_cascades == []
    assert "ON DELETE RESTRICT" in sql
