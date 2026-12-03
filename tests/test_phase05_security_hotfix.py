"""
Phase 0.5 Security Hotfix tests.
Runs against an isolated temporary SQLite database so remote DBs are untouched.
"""
import os
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# Import `app` package first so app/__init__.py's load_dotenv(override=True) runs
# before we point DATABASE_URL at our isolated temporary SQLite database.
import app as _app_pkg  # noqa: E402

_TMP_DB = os.path.join(tempfile.gettempdir(), f"maitred_phase05_{uuid.uuid4().hex}.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP_DB.replace(os.sep, '/')}"
os.environ["SKIP_AUTO_MIGRATION"] = "true"
os.environ["SKIP_DEFAULT_SEEDING"] = "true"
os.environ["ENVIRONMENT"] = "test"
os.environ["APP_ENV"] = "test"

import pytest
from fastapi.testclient import TestClient
from jose import jwt

from app.db import Base, engine, SessionLocal
from app.main import app
from app.models.restaurant import Restaurant
from app.models.user import User
from app.models.customer import Customer
from app.models.order import Order
from app.models.table import Table
from app.models.delivery import DeliveryPartner, DeliveryAssignment
from app.routes.customer import _build_token
from app.utils.auth import SECRET_KEY, ALGORITHM, create_token, hash_password


@pytest.fixture(scope="module")
def test_env():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        r1 = Restaurant(id=1, name="Branch One")
        r2 = Restaurant(id=2, name="Branch Two")
        db.add_all([r1, r2])
        db.flush()

        super_admin = User(
            name="Super", email="super@test.local",
            password_hash=hash_password("pw"), role="SUPER_ADMIN",
            restaurant_id=None, is_active=True, is_approved=True,
        )
        branch_admin = User(
            name="Admin1", email="admin1@test.local",
            password_hash=hash_password("pw"), role="ADMIN",
            restaurant_id=1, is_active=True, is_approved=True,
        )
        hotel_admin = User(
            name="Mgr1", email="mgr1@test.local",
            password_hash=hash_password("pw"), role="HOTEL_ADMIN",
            restaurant_id=1, is_active=True, is_approved=True,
        )
        branch2_admin = User(
            name="Mgr2", email="mgr2@test.local",
            password_hash=hash_password("pw"), role="HOTEL_ADMIN",
            restaurant_id=2, is_active=True, is_approved=True,
        )
        inactive_user = User(
            name="Inactive", email="inactive@test.local",
            password_hash=hash_password("pw"), role="CASHIER",
            restaurant_id=1, is_active=False, is_approved=True,
        )
        unapproved_waiter = User(
            name="PendingWaiter", email="waiter_p@test.local",
            phone="9000000001", password_hash=hash_password("pw"),
            role="WAITER", restaurant_id=1, is_active=True, is_approved=False,
        )
        approved_waiter = User(
            name="OkWaiter", email="waiter_ok@test.local",
            phone="9000000002", password_hash=hash_password("pw"),
            role="WAITER", restaurant_id=1, is_active=True, is_approved=True,
        )
        db.add_all([super_admin, branch_admin, hotel_admin, branch2_admin, inactive_user, unapproved_waiter, approved_waiter])
        db.flush()

        t1 = Table(id=1, restaurant_id=1, table_number="T-01")
        t2 = Table(id=2, restaurant_id=2, table_number="T-01")
        db.add_all([t1, t2])
        db.flush()

        cust = Customer(id=1, phone="+919111111111", name="Cust One")
        db.add(cust)
        db.flush()

        ord1 = Order(id=1, restaurant_id=1, table_id=1, status="CONFIRMED", order_type="DELIVERY", total_amount=100.0, customer_phone="+919111111111")
        ord2 = Order(id=2, restaurant_id=2, table_id=2, status="CONFIRMED", order_type="DELIVERY", total_amount=200.0, customer_phone="+919222222222")
        db.add_all([ord1, ord2])
        db.flush()

        rider = DeliveryPartner(id=1, name="Rider1", phone="9888888888", is_active=True, is_online=True, is_available=True)
        db.add(rider)
        db.flush()

        da = DeliveryAssignment(id=1, order_id=1, rider_id=1, status="ASSIGNED")
        db.add(da)
        db.commit()

        yield {
            "super_admin": super_admin,
            "branch_admin": branch_admin,
            "hotel_admin": hotel_admin,
            "branch2_admin": branch2_admin,
            "inactive_user": inactive_user,
            "unapproved_waiter": unapproved_waiter,
            "approved_waiter": approved_waiter,
            "cust": cust,
            "ord1": ord1,
            "ord2": ord2,
            "rider": rider,
        }
    finally:
        db.close()
        engine.dispose()
        if os.path.exists(_TMP_DB):
            try:
                os.remove(_TMP_DB)
            except OSError:
                pass


@pytest.fixture
def client(test_env):
    return TestClient(app)


def test_dummy_token_rejected(client):
    import base64, json
    raw = base64.b64encode(json.dumps({"id": 1, "role": "SUPER_ADMIN"}).encode()).decode()
    res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer dummy_token_{raw}"})
    assert res.status_code == 401

    res_ref = client.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer dummy_token_{raw}"})
    assert res_ref.status_code == 401


def test_nonexistent_user_id_in_token_has_no_fallback(client):
    now = datetime.utcnow()
    token = jwt.encode(
        {
            "user_id": "999999",
            "sub": "999999",
            "email": "super@test.local",
            "role": "SUPER_ADMIN",
            "exp": now + timedelta(minutes=30),
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401

    res_ref = client.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    assert res_ref.status_code == 401


def test_inactive_and_unapproved_users_blocked(client, test_env):
    inactive_tok = create_token(test_env["inactive_user"])
    res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {inactive_tok}"})
    assert res.status_code == 401

    res_login = client.post("/api/v1/auth/login", json={"email": "inactive@test.local", "password": "pw"})
    assert res_login.status_code == 401

    waiter_tok = create_token(test_env["unapproved_waiter"])
    res_w = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {waiter_tok}"})
    assert res_w.status_code == 403

    res_w_login = client.post("/api/v1/auth/login", json={"email": "waiter_p@test.local", "password": "pw"})
    assert res_w_login.status_code == 403


def test_admin_is_not_treated_as_super_admin(client, test_env):
    admin_tok = create_token(test_env["branch_admin"])
    res = client.get("/api/v1/restaurants/2", headers={"Authorization": f"Bearer {admin_tok}"})
    assert res.status_code == 403

    res_own = client.get("/api/v1/restaurants/1", headers={"Authorization": f"Bearer {admin_tok}"})
    assert res_own.status_code == 200

    # Branch ADMIN cannot log in claiming SUPER_ADMIN role
    res_login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin1@test.local", "password": "pw", "role": "SUPER_ADMIN"},
    )
    assert res_login.status_code == 403


def test_delivery_and_chat_require_auth(client, test_env):
    assert client.post("/api/chat", json={"contents": []}).status_code == 401
    assert client.get("/api/v1/delivery/orders/available").status_code == 401
    assert client.get("/api/v1/delivery/orders/1/assignment").status_code == 401
    assert client.post("/api/v1/delivery/assignments", json={"order_id": 1, "rider_id": 1}).status_code == 401

    # Cross-branch staff cannot assign order 2 using branch 1 admin token
    mgr_tok = create_token(test_env["hotel_admin"])
    res_cross = client.post(
        "/api/v1/delivery/assignments",
        json={"order_id": 2, "rider_id": 1},
        headers={"Authorization": f"Bearer {mgr_tok}"},
    )
    assert res_cross.status_code == 403

    # Branch 1 staff sees only branch 1 assignment
    res_ok = client.get("/api/v1/delivery/orders/1/assignment", headers={"Authorization": f"Bearer {mgr_tok}"})
    assert res_ok.status_code == 200
    res_other = client.get("/api/v1/delivery/orders/2/assignment", headers={"Authorization": f"Bearer {mgr_tok}"})
    assert res_other.status_code == 403


def test_kds_terminal_login_locked_down_and_scoped(client, test_env):
    # Unauthenticated request is rejected
    res_unauth = client.post("/api/v1/auth/kds-terminal-login", json={"restaurant_id": 1, "device_id": "kds-screen-01"})
    assert res_unauth.status_code == 401

    # Branch 1 manager cannot obtain KDS token for Branch 2
    mgr_tok = create_token(test_env["hotel_admin"])
    res_cross = client.post(
        "/api/v1/auth/kds-terminal-login",
        json={"restaurant_id": 2, "device_id": "kds-screen-01"},
        headers={"Authorization": f"Bearer {mgr_tok}"},
    )
    assert res_cross.status_code == 403

    # Branch 1 manager obtains 12h-default, revocable, device-bound, branch-bound KDS token
    res_ok = client.post(
        "/api/v1/auth/kds-terminal-login",
        json={"restaurant_id": 1, "device_id": "kds-screen-01"},
        headers={"Authorization": f"Bearer {mgr_tok}"},
    )
    assert res_ok.status_code == 200
    body = res_ok.json()
    assert body["expires_in"] == 43200
    assert body["jti"]
    assert body["user"]["role"] == "KDS_TERMINAL"
    kds_tok = body["access_token"]

    # Device mismatch header rejected
    res_wrong_dev = client.get(
        "/api/v1/orders/live",
        headers={"Authorization": f"Bearer {kds_tok}", "X-Device-Id": "other-device"},
    )
    assert res_wrong_dev.status_code == 403

    # Matching device works for own branch live orders
    res_live = client.get(
        "/api/v1/orders/live",
        headers={"Authorization": f"Bearer {kds_tok}", "X-Device-Id": "kds-screen-01"},
    )
    assert res_live.status_code == 200

    # KDS token cannot settle/modify payment status even on own branch
    assert client.patch(
        "/api/v1/orders/1/payment-status",
        json={"payment_status": "PAID"},
        headers={"Authorization": f"Bearer {kds_tok}", "X-Device-Id": "kds-screen-01"},
    ).status_code == 403

    # KDS token cannot access other branch or refresh as staff
    assert client.get(
        "/api/v1/orders/live?restaurant_id=2",
        headers={"Authorization": f"Bearer {kds_tok}", "X-Device-Id": "kds-screen-01"},
    ).status_code == 403
    assert client.post(
        "/api/v1/auth/refresh",
        headers={"Authorization": f"Bearer {kds_tok}"},
    ).status_code == 403

    # Cross-branch admin cannot revoke Branch 1 KDS session; Branch 1 manager can
    b2_tok = create_token(test_env["branch2_admin"])
    assert client.post(
        "/api/v1/auth/kds-terminal-revoke",
        json={"jti": body["jti"]},
        headers={"Authorization": f"Bearer {b2_tok}"},
    ).status_code == 403

    res_rev = client.post(
        "/api/v1/auth/kds-terminal-revoke",
        json={"jti": body["jti"]},
        headers={"Authorization": f"Bearer {mgr_tok}"},
    )
    assert res_rev.status_code == 200
    assert res_rev.json()["revoked_count"] == 1

    # Revoked KDS token is immediately rejected server-side
    assert client.get(
        "/api/v1/orders/live",
        headers={"Authorization": f"Bearer {kds_tok}", "X-Device-Id": "kds-screen-01"},
    ).status_code == 401

    # Logout with a new KDS token also revokes server-side
    res_ok2 = client.post(
        "/api/v1/auth/kds-terminal-login",
        json={"restaurant_id": 1, "device_id": "kds-screen-02"},
        headers={"Authorization": f"Bearer {mgr_tok}"},
    )
    assert res_ok2.status_code == 200
    kds_tok2 = res_ok2.json()["access_token"]
    assert client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {kds_tok2}"},
    ).status_code == 200
    assert client.get(
        "/api/v1/orders/live",
        headers={"Authorization": f"Bearer {kds_tok2}", "X-Device-Id": "kds-screen-02"},
    ).status_code == 401


def test_refresh_rejects_tokens_expired_over_24h(client, test_env):
    now = datetime.now(timezone.utc)
    mgr = test_env["hotel_admin"]

    # Expired 2 hours ago (within 24h window) -> allowed
    recent_exp_tok = jwt.encode(
        {
            "user_id": str(mgr.id),
            "sub": str(mgr.id),
            "role": mgr.role,
            "restaurant_id": mgr.restaurant_id,
            "exp": now - timedelta(hours=2),
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    res_ok = client.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {recent_exp_tok}"})
    assert res_ok.status_code == 200
    assert "access_token" in res_ok.json()

    # Expired 25 hours ago (older than 24h) -> rejected 401
    stale_exp_tok = jwt.encode(
        {
            "user_id": str(mgr.id),
            "sub": str(mgr.id),
            "role": mgr.role,
            "restaurant_id": mgr.restaurant_id,
            "exp": now - timedelta(hours=25),
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    res_stale = client.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {stale_exp_tok}"})
    assert res_stale.status_code == 401


def test_customer_token_has_exp_and_rejects_expless_legacy(client, test_env):
    cust = test_env["cust"]
    tok = _build_token(cust.phone, cust.id)
    decoded = jwt.decode(tok, SECRET_KEY, algorithms=[ALGORITHM])
    assert "exp" in decoded

    res = client.get(f"/api/v1/public/customers/{cust.id}/profile", headers={"Authorization": f"Bearer {tok}"})
    assert res.status_code == 200

    # Legacy token without exp must be rejected
    legacy_tok = jwt.encode(
        {"sub": cust.phone, "user_id": str(cust.id), "role": "CUSTOMER", "account_type": "CUSTOMER"},
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    res_legacy = client.get(f"/api/v1/public/customers/{cust.id}/profile", headers={"Authorization": f"Bearer {legacy_tok}"})
    assert res_legacy.status_code == 401
