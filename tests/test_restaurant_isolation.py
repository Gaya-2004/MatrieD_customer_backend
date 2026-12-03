import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from jose import jwt
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.main import app
from app.middleware import jwt_middleware
from app.models.customer import Customer
from app.models.inventory import InventoryItem
from app.models.menu import MenuCategory, MenuItem
from app.models.operations import DiscountConfig, Expense, KOTTicket, RefundRecord, RestaurantCounter, TaxConfig
from app.models.order import Order, OrderItem
from app.models.restaurant import Restaurant
from app.models.table import Table
from app.models.user import User
from app.routes import auth as auth_route
from app.routes import customer as customer_route
from app.routes import inventory as inventory_route
from app.routes import menu as menu_route
from app.routes import operations as ops_route
from app.routes import orders as orders_route
from app.routes import reports as reports_route
from app.routes import restaurants as rest_route
from app.routes import table as table_route
from app.utils import dependencies as deps_module
from app.utils.auth import ALGORITHM, SECRET_KEY, create_token, hash_password


class RestaurantIsolationTestSuite(unittest.TestCase):
    """End-to-end verification of restaurant-wise data isolation, cashier logins, and RBAC."""

    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=cls.engine)
        cls.TestingSessionLocal = sessionmaker(bind=cls.engine)

        def override_get_db():
            db = cls.TestingSessionLocal()
            try:
                yield db
            finally:
                db.close()

        cls._prev_overrides = dict(app.dependency_overrides)
        for dep in (
            auth_route.get_db,
            menu_route.get_db,
            orders_route.get_db,
            reports_route.get_db,
            ops_route.get_db,
            rest_route.get_db,
            inventory_route.get_db,
            table_route.get_db,
            customer_route.get_db,
            deps_module.get_db,
        ):
            app.dependency_overrides[dep] = override_get_db

        cls._orig_deps_session = getattr(deps_module, "SessionLocal", None)
        if cls._orig_deps_session is not None:
            deps_module.SessionLocal = cls.TestingSessionLocal

        cls.client = TestClient(app)

        db = cls.TestingSessionLocal()
        try:
            restaurants = [
                Restaurant(id=1, name="MaitreD veg and non veg hotel", tax_rate=5.0),
                Restaurant(id=2, name="MaitreD Veg and Non Veg Special", tax_rate=5.0),
                Restaurant(id=26, name="Data udipi mugalivakkam", tax_rate=12.0),
                Restaurant(id=27, name="Data Udipi MGR Nagar", tax_rate=5.0),
            ]
            db.add_all(restaurants)
            db.flush()

            cls.pw = "TestPass@2026"
            pw_hash = hash_password(cls.pw)

            super_admin = User(id=100, name="Super Owner", email="owner@maitred.com", password_hash=pw_hash, role="SUPER_ADMIN", restaurant_id=None, is_active=True, is_approved=True)
            mgr1 = User(id=101, name="Manager 1", email="mgr1@maitred.com", password_hash=pw_hash, role="HOTEL_ADMIN", restaurant_id=1, is_active=True, is_approved=True)
            mgr2 = User(id=102, name="Manager 2", email="mgr2@maitred.com", password_hash=pw_hash, role="HOTEL_ADMIN", restaurant_id=2, is_active=True, is_approved=True)
            cashiers = [
                User(id=201, name="Cashier 1", email="cashier1@maitred.com", password_hash=pw_hash, role="CASHIER", restaurant_id=1, is_active=True, is_approved=True),
                User(id=202, name="Cashier 2", email="cashier2@maitred.com", password_hash=pw_hash, role="CASHIER", restaurant_id=2, is_active=True, is_approved=True),
                User(id=203, name="Cashier 3", email="cashier3@maitred.com", password_hash=pw_hash, role="CASHIER", restaurant_id=26, is_active=True, is_approved=True),
                User(id=204, name="Cashier 4", email="cashier4@maitred.com", password_hash=pw_hash, role="CASHIER", restaurant_id=27, is_active=True, is_approved=True),
            ]
            cust1 = Customer(id=301, name="Customer One", email="cust1@example.com", phone="9000000001")
            db.add_all([super_admin, mgr1, mgr2, *cashiers, cust1])
            db.flush()
            cls.cust_token = create_token(cust1, account_type="CUSTOMER")

            cat1 = MenuCategory(id=11, restaurant_id=1, name="Breakfast R1", description="South Indian")
            cat2 = MenuCategory(id=12, restaurant_id=2, name="Breakfast R2", description="South Indian")
            cat3 = MenuCategory(id=13, restaurant_id=26, name="Breakfast R3", description="South Indian")
            cat4 = MenuCategory(id=14, restaurant_id=27, name="Breakfast R4", description="South Indian")
            db.add_all([cat1, cat2, cat3, cat4])
            db.flush()

            items = [
                MenuItem(id=501, restaurant_id=1, category_id=11, name="Idli R1", price=40.0, is_available=True, is_deleted=False),
                MenuItem(id=502, restaurant_id=2, category_id=12, name="Dosa R2", price=80.0, is_available=True, is_deleted=False),
                MenuItem(id=503, restaurant_id=26, category_id=13, name="Pongal R3", price=60.0, is_available=True, is_deleted=False),
                MenuItem(id=504, restaurant_id=27, category_id=14, name="Vada R4", price=35.0, is_available=True, is_deleted=False),
            ]
            db.add_all(items)
            db.commit()
        finally:
            db.close()

    @classmethod
    def tearDownClass(cls):
        if cls._orig_deps_session is not None:
            deps_module.SessionLocal = cls._orig_deps_session
        app.dependency_overrides = cls._prev_overrides
        cls.engine.dispose()

    def _login(self, email: str, password: str = None, role: str = None) -> dict:
        payload = {"email": email, "password": password or self.pw}
        if role:
            payload["role"] = role
        res = self.client.post("/api/v1/auth/login", json=payload)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def _auth_header(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    # ── TEST A: Cashier Authentication & Password Management ──────────────────
    def test_a_cashier_authentication_and_password_reset(self):
        expected = [
            ("cashier1@maitred.com", 1, "MaitreD veg and non veg hotel"),
            ("cashier2@maitred.com", 2, "MaitreD Veg and Non Veg Special"),
            ("cashier3@maitred.com", 26, "Data udipi mugalivakkam"),
            ("cashier4@maitred.com", 27, "Data Udipi MGR Nagar"),
        ]
        for email, expected_rid, expected_name in expected:
            data = self._login(email, role="CASHIER")
            self.assertEqual(data["user"]["restaurant_id"], expected_rid)
            self.assertEqual(data["user"]["restaurant_name"], expected_name)
            self.assertEqual(data["user"]["role"], "CASHIER")

        # Unauthenticated signup blocked
        unauth_signup = self.client.post("/api/v1/auth/signup", json={
            "name": "Hacker", "email": "hack@maitred.com", "password": "Password123", "role": "CASHIER", "restaurant_id": 1
        })
        self.assertIn(unauth_signup.status_code, (401, 403))

        # Cross-restaurant cashier password reset blocked (Mgr 1 cannot reset Cashier 2)
        mgr1 = self._login("mgr1@maitred.com", role="HOTEL_ADMIN")
        cross_reset = self.client.post(
            "/api/v1/cashiers/202/reset-password",
            json={"password": "NewPassword@1"},
            headers=self._auth_header(mgr1["access_token"]),
        )
        self.assertEqual(cross_reset.status_code, 403)

        # Admin password reset works for cashier4 and invalidates old password
        owner = self._login("owner@maitred.com", role="SUPER_ADMIN")
        ok_reset = self.client.post(
            "/api/v1/cashiers/204/reset-password",
            json={"password": "RotatedPass@99"},
            headers=self._auth_header(owner["access_token"]),
        )
        self.assertEqual(ok_reset.status_code, 200)
        old_try = self.client.post("/api/v1/auth/login", json={"email": "cashier4@maitred.com", "password": self.pw})
        self.assertEqual(old_try.status_code, 401)
        new_try = self.client.post("/api/v1/auth/login", json={"email": "cashier4@maitred.com", "password": "RotatedPass@99", "role": "CASHIER"})
        self.assertEqual(new_try.status_code, 200, new_try.text)
        self.assertEqual(new_try.json()["user"]["restaurant_id"], 27)
        # Restore original test password for cashier4
        self.client.post(
            "/api/v1/cashiers/204/reset-password",
            json={"password": self.pw},
            headers=self._auth_header(owner["access_token"]),
        )

    # ── TEST B: Restaurant-Specific Menu & Category Isolation ─────────────────
    def test_b_menu_and_category_isolation(self):
        mgr1 = self._login("mgr1@maitred.com", role="HOTEL_ADMIN")
        c1 = self._login("cashier1@maitred.com", role="CASHIER")
        c2 = self._login("cashier2@maitred.com", role="CASHIER")
        c3 = self._login("cashier3@maitred.com", role="CASHIER")

        # Create a new category & menu item strictly in Restaurant 1
        cat_res = self.client.post(
            "/api/v1/menu/categories",
            json={"name": "R1 Sweets", "description": "South Indian"},
            headers=self._auth_header(mgr1["access_token"]),
        )
        self.assertEqual(cat_res.status_code, 200, cat_res.text)
        r1_cat_id = cat_res.json()["id"]
        self.assertEqual(cat_res.json()["restaurant_id"], 1)

        item_res = self.client.post(
            "/api/v1/menu/items",
            json={"name": "Mysore Pak R1 Only", "category_id": r1_cat_id, "price": 95.0, "quantity": 20, "image_url": "/static/images/test.png"},
            headers=self._auth_header(mgr1["access_token"]),
        )
        self.assertEqual(item_res.status_code, 200, item_res.text)
        r1_item_id = item_res.json()["id"]
        self.assertEqual(item_res.json()["restaurant_id"], 1)

        # Verify Restaurant 1 sees it, Restaurants 2 & 3 do NOT
        c1_items = self.client.get("/api/v1/menu/items", headers=self._auth_header(c1["access_token"])).json()
        c2_items = self.client.get("/api/v1/menu/items", headers=self._auth_header(c2["access_token"])).json()
        c3_items = self.client.get("/api/v1/menu/items", headers=self._auth_header(c3["access_token"])).json()

        self.assertTrue(all(i["restaurant_id"] == 1 for i in c1_items))
        self.assertTrue(any(i["id"] == r1_item_id for i in c1_items))
        self.assertTrue(all(i["restaurant_id"] == 2 for i in c2_items))
        self.assertFalse(any(i["id"] == r1_item_id for i in c2_items))
        self.assertTrue(all(i["restaurant_id"] == 26 for i in c3_items))
        self.assertFalse(any(i["id"] == r1_item_id for i in c3_items))

        # Editing Restaurant 1 item price does not affect Restaurant 2
        upd = self.client.patch(
            f"/api/v1/menu/items/{r1_item_id}",
            json={"price": 110.0},
            headers=self._auth_header(mgr1["access_token"]),
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["price"], 110.0)

        # Deleting Restaurant 1 item preserves all other restaurants' items
        del_res = self.client.delete(f"/api/v1/menu/items/{r1_item_id}", headers=self._auth_header(mgr1["access_token"]))
        self.assertIn(del_res.status_code, (200, 204))
        c2_after = self.client.get("/api/v1/menu/items", headers=self._auth_header(c2["access_token"])).json()
        self.assertTrue(any(i["id"] == 502 for i in c2_after))

        # Cashier 1 cannot create POS order using Restaurant 2's item ID (502)
        bad_order = self.client.post(
            "/api/v1/orders",
            json={"order_type": "Takeaway", "payment_method": "Cash", "cart": [{"id": 502, "quantity": 1, "price": 80.0}], "total_amount": 80.0},
            headers=self._auth_header(c1["access_token"]),
        )
        self.assertEqual(bad_order.status_code, 403, bad_order.text)

    # ── TEST C & D: POS Order, Billing, KOT & Report Isolation ────────────────
    def test_cd_pos_orders_kot_and_reports_isolation(self):
        c1 = self._login("cashier1@maitred.com", role="CASHIER")
        c2 = self._login("cashier2@maitred.com", role="CASHIER")
        owner = self._login("owner@maitred.com", role="SUPER_ADMIN")

        # Cashier 1 creates order in Restaurant 1 (amount 80.0)
        o1_res = self.client.post(
            "/api/v1/orders",
            json={
                "order_type": "Takeaway",
                "table_number": "takeaway",
                "payment_method": "Cash",
                "cart": [{"id": 501, "quantity": 2, "price": 40.0}],
                "subtotal": 80.0,
                "total_amount": 80.0,
            },
            headers=self._auth_header(c1["access_token"]),
        )
        self.assertEqual(o1_res.status_code, 200, o1_res.text)
        o1_id = o1_res.json()["orderId"]

        # Cashier 2 creates order in Restaurant 2 (amount 240.0 via UPI)
        o2_res = self.client.post(
            "/api/v1/orders",
            json={
                "order_type": "Dine-in",
                "table_number": "3",
                "payment_method": "UPI",
                "cart": [{"id": 502, "quantity": 3, "price": 80.0}],
                "subtotal": 240.0,
                "total_amount": 240.0,
            },
            headers=self._auth_header(c2["access_token"]),
        )
        self.assertEqual(o2_res.status_code, 200, o2_res.text)
        o2_id = o2_res.json()["orderId"]

        # Orders list isolation
        c1_orders = self.client.get("/api/v1/orders", headers=self._auth_header(c1["access_token"])).json()
        c2_orders = self.client.get("/api/v1/orders", headers=self._auth_header(c2["access_token"])).json()
        self.assertTrue(all(o["restaurant_id"] == 1 for o in c1_orders))
        self.assertTrue(any(o["order_id"] == o1_id for o in c1_orders))
        self.assertFalse(any(o["order_id"] == o2_id for o in c1_orders))
        self.assertTrue(all(o["restaurant_id"] == 2 for o in c2_orders))
        self.assertTrue(any(o["order_id"] == o2_id for o in c2_orders))

        # Per-restaurant KOT isolation
        kots_r1 = self.client.get("/api/v1/kots", headers=self._auth_header(c1["access_token"])).json()
        kots_r2 = self.client.get("/api/v1/kots", headers=self._auth_header(c2["access_token"])).json()
        self.assertTrue(len(kots_r1) >= 1 and all(k["restaurant_id"] == 1 for k in kots_r1))
        self.assertTrue(len(kots_r2) >= 1 and all(k["restaurant_id"] == 2 for k in kots_r2))

        # Add expense to Restaurant 1 via Manager 1 (cashier correctly blocked) & verify report isolation
        mgr1 = self._login("mgr1@maitred.com", role="HOTEL_ADMIN")
        cashier_exp_blocked = self.client.post(
            "/api/v1/expenses",
            json={"title": "Should Fail", "category": "Supplies", "amount": 10.0},
            headers=self._auth_header(c1["access_token"]),
        )
        self.assertEqual(cashier_exp_blocked.status_code, 403)

        exp1 = self.client.post(
            "/api/v1/expenses",
            json={"title": "Milk Purchase R1", "category": "Supplies", "amount": 25.0},
            headers=self._auth_header(mgr1["access_token"]),
        )
        self.assertEqual(exp1.status_code, 200, exp1.text)

        rep_r1 = self.client.get("/api/v1/reports?restaurant_id=1&period=daily", headers=self._auth_header(owner["access_token"])).json()
        rep_r2 = self.client.get("/api/v1/reports?restaurant_id=2&period=daily", headers=self._auth_header(owner["access_token"])).json()

        self.assertEqual(rep_r1["restaurant_id"], 1)
        self.assertEqual(rep_r1["summary"]["today_revenue"]["value"], 80.0)
        self.assertEqual(rep_r1["expenses_total"], 25.0)
        self.assertEqual(rep_r2["restaurant_id"], 2)
        self.assertEqual(rep_r2["summary"]["today_revenue"]["value"], 240.0)
        self.assertEqual(rep_r2["expenses_total"], 0.0)

    # ── TEST E: Security, IDOR & JWT Claim Manipulation ───────────────────────
    def test_e_security_idor_and_jwt_tampering(self):
        c1 = self._login("cashier1@maitred.com", role="CASHIER")
        c2 = self._login("cashier2@maitred.com", role="CASHIER")

        # 1. Tampered JWT where Cashier 201 (restaurant_id=1 in DB) claims restaurant_id=2
        tampered_token = jwt.encode(
            {
                "id": 201,
                "email": "cashier1@maitred.com",
                "role": "CASHIER",
                "restaurant_id": 2,
                "exp": int(datetime.now(timezone.utc).timestamp()) + 3600,
            },
            SECRET_KEY,
            algorithm=ALGORITHM,
        )
        tamper_res = self.client.get("/api/v1/orders", headers=self._auth_header(tampered_token))
        self.assertIn(tamper_res.status_code, (401, 403))

        # 2. Legacy dummy_token_ bypass must be rejected with 401
        dummy_res = self.client.get("/api/v1/orders", headers=self._auth_header("dummy_token_admin"))
        self.assertEqual(dummy_res.status_code, 401)

        # 3. Cashier 1 passing ?restaurant_id=2 query param must be rejected with 403
        switch_res = self.client.get("/api/v1/menu/items?restaurant_id=2", headers=self._auth_header(c1["access_token"]))
        self.assertEqual(switch_res.status_code, 403)

        # 4. Create order in Restaurant 2, verify Cashier 1 cannot read it directly (IDOR)
        o2_res = self.client.post(
            "/api/v1/orders",
            json={"order_type": "Takeaway", "payment_method": "Cash", "cart": [{"id": 502, "quantity": 1, "price": 80.0}], "total_amount": 80.0},
            headers=self._auth_header(c2["access_token"]),
        )
        o2_id = o2_res.json()["orderId"]
        idor_get = self.client.get(f"/api/v1/orders/{o2_id}", headers=self._auth_header(c1["access_token"]))
        self.assertEqual(idor_get.status_code, 403)

        # 5. Manager 1 cannot update/delete Restaurant 2's menu item 502
        mgr1 = self._login("mgr1@maitred.com", role="HOTEL_ADMIN")
        cross_patch = self.client.patch(
            "/api/v1/menu/items/502",
            json={"price": 1.0},
            headers=self._auth_header(mgr1["access_token"]),
        )
        self.assertEqual(cross_patch.status_code, 403)

    # ── TEST F: Discounts, Taxes, Inventory & Customer Cross-Restaurant Block ─
    def test_f_operations_inventory_and_customer_orders(self):
        mgr1 = self._login("mgr1@maitred.com", role="HOTEL_ADMIN")
        mgr2 = self._login("mgr2@maitred.com", role="HOTEL_ADMIN")

        # Restaurant-specific discount code on R1 only
        d_res = self.client.post(
            "/api/v1/discounts",
            json={"code": "R1ONLY", "discount_type": "PERCENT", "value": 10.0, "min_order_amount": 50.0},
            headers=self._auth_header(mgr1["access_token"]),
        )
        self.assertEqual(d_res.status_code, 200, d_res.text)

        val_r1 = self.client.post(
            "/api/v1/discounts/validate",
            json={"code": "R1ONLY", "subtotal": 100.0},
            headers=self._auth_header(mgr1["access_token"]),
        )
        self.assertEqual(val_r1.status_code, 200)
        self.assertEqual(val_r1.json()["discount_amount"], 10.0)

        # Same code must NOT validate inside Restaurant 2
        val_r2 = self.client.post(
            "/api/v1/discounts/validate",
            json={"code": "R1ONLY", "subtotal": 100.0},
            headers=self._auth_header(mgr2["access_token"]),
        )
        self.assertEqual(val_r2.status_code, 404)

        # Inventory isolation: item added in R1 must not appear in R2
        inv1 = self.client.post(
            "/api/v1/inventory",
            json={"name": "R1 Special Oil", "open_stock": 15.0, "balance": 15.0, "unit": "L"},
            headers=self._auth_header(mgr1["access_token"]),
        )
        self.assertEqual(inv1.status_code, 200, inv1.text)
        inv2_list = self.client.get("/api/v1/inventory", headers=self._auth_header(mgr2["access_token"])).json()
        self.assertFalse(any(i.get("name") == "R1 Special Oil" for i in inv2_list))

        # Customer mobile order rejecting cross-restaurant menu item injection
        bad_cust_order = self.client.post(
            "/api/orders?restaurant_id=1",
            json={
                "order_type": "Takeaway",
                "cart": [{"id": 502, "quantity": 1, "price": 80.0}],
                "total_amount": 80.0,
            },
            headers=self._auth_header(self.cust_token),
        )
        self.assertIn(bad_cust_order.status_code, (400, 403, 404), bad_cust_order.text)


if __name__ == "__main__":
    unittest.main()
