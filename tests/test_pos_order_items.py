import os
import sys
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.main import app
from app.models.dine_in_session import DineInSession
from app.models.menu import MenuCategory, MenuItem
from app.models.order import Order, OrderItem
from app.models.restaurant import Restaurant
from app.models.table import Table
from app.models.user import User
from app.routes import orders as orders_route
from app.routes import reports as reports_route
from app.utils import dependencies as deps_module
from app.utils.auth import create_token


class PosOrderItemsTestSuite(unittest.TestCase):
    """Isolated tests for POS order creation, item validation, atomicity, and idempotency."""

    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=cls.engine)
        cls.TestingSessionLocal = sessionmaker(bind=cls.engine)

        db = cls.TestingSessionLocal()
        try:
            restaurant = Restaurant(id=1, name="MaitreD Test Kitchen")
            db.add(restaurant)
            db.flush()

            cashier = User(
                id=14,
                name="Cashier Staff",
                email="cashier_test@maitred.com",
                password_hash="fakehash",
                role="CASHIER",
                restaurant_id=1,
                is_active=True,
            )
            db.add(cashier)

            category = MenuCategory(id=1, restaurant_id=1, name="South Indian")
            db.add(category)
            db.flush()

            item1 = MenuItem(
                id=549,
                restaurant_id=1,
                category_id=1,
                name="Idly (2)",
                price=35.0,
                is_available=True,
            )
            item2 = MenuItem(
                id=83,
                restaurant_id=1,
                category_id=1,
                name="Ghee Dosai",
                price=120.0,
                is_available=True,
            )
            db.add_all([item1, item2])
            db.commit()
            db.refresh(cashier)
            cls.cashier = cashier
        finally:
            db.close()

        cls.token = create_token(cls.cashier)
        cls.headers = {
            "Authorization": f"Bearer {cls.token}",
            "Content-Type": "application/json",
        }

        def override_get_db():
            db_session = cls.TestingSessionLocal()
            try:
                yield db_session
            finally:
                db_session.close()

        cls._prev_overrides = dict(app.dependency_overrides)
        app.dependency_overrides[orders_route.get_db] = override_get_db
        app.dependency_overrides[reports_route.get_db] = override_get_db
        app.dependency_overrides[deps_module.get_db] = override_get_db
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides = cls._prev_overrides
        cls.engine.dispose()

    def setUp(self):
        db = self.TestingSessionLocal()
        try:
            db.query(OrderItem).delete()
            db.query(Order).delete()
            db.query(DineInSession).delete()
            db.query(Table).delete()
            db.commit()
        finally:
            db.close()

    def test_01_online_pos_order_cart_format_and_report_visibility(self):
        """Online POS order using standard `cart` payload saves Order + OrderItem rows."""
        payload = {
            "table_number": "takeaway",
            "order_type": "TAKEAWAY",
            "payment_method": "Cash",
            "cart": [{"id": 549, "quantity": 2, "price": 35.0}],
            "total_amount": 70.0,
            "customer_phone": "9876543210",
        }
        res = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertIn("orderId", data)
        self.assertEqual(data["message"], "Order created successfully")

        db = self.TestingSessionLocal()
        try:
            order = db.query(Order).filter(Order.id == data["orderId"]).first()
            self.assertIsNotNone(order)
            self.assertEqual(len(order.items), 1)
            self.assertEqual(order.items[0].menu_item_id, 549)
            self.assertEqual(order.items[0].quantity, 2)
            self.assertEqual(order.items[0].price, 35.0)
        finally:
            db.close()

        today_ist = (datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
        rep = self.client.get(
            f"/api/v1/reports/total-sales?restaurant_id=1&date={today_ist}",
            headers=self.headers,
        )
        self.assertEqual(rep.status_code, 200, rep.text)
        orders_history = rep.json()["orders"]
        self.assertEqual(len(orders_history), 1)
        self.assertEqual(orders_history[0]["items_count"], 2)
        self.assertIn("Idly (2) x2", orders_history[0]["items_summary"])

    def test_02_pos_order_items_format_and_field_aliases(self):
        """POS order using `items` array and `menu_item_id`/`qty`/`unit_price` aliases saves items."""
        payload = {
            "table_number": "T-5",
            "order_type": "DINE-IN",
            "payment_method": "UPI",
            "items": [
                {"menu_item_id": 83, "qty": 1, "unit_price": 120.0},
                {"item_id": 549, "quantity": 2, "rate": 35.0},
            ],
            "total_amount": 190.0,
        }
        res = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        order_id = res.json()["orderId"]

        db = self.TestingSessionLocal()
        try:
            items = db.query(OrderItem).filter(OrderItem.order_id == order_id).all()
            self.assertEqual(len(items), 2)
            by_menu = {it.menu_item_id: it for it in items}
            self.assertEqual(by_menu[83].quantity, 1)
            self.assertEqual(by_menu[83].price, 120.0)
            self.assertEqual(by_menu[549].quantity, 2)
            self.assertEqual(by_menu[549].price, 35.0)
        finally:
            db.close()

    def test_03_offline_synced_pos_order_and_idempotent_replay(self):
        """Offline-synced POS order honors business timestamp, saves items, and replays idempotently."""
        outage_time = (datetime.utcnow() - timedelta(hours=3)).replace(microsecond=0)
        offline_key = f"ord_{int(outage_time.replace(tzinfo=timezone.utc).timestamp() * 1000)}_ovt7hi"
        headers = {
            **self.headers,
            "Idempotency-Key": offline_key,
            "X-Original-Timestamp": outage_time.isoformat() + "Z",
        }
        payload = {
            "client_order_id": offline_key,
            "table_number": "Dine In",
            "order_type": "DINE-IN",
            "payment_method": "Cash",
            "items": [{"menu_item_id": 549, "quantity": 1, "price": 35.0}],
            "total_amount": 35.0,
        }

        res1 = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=headers)
        self.assertEqual(res1.status_code, 200, res1.text)
        data1 = res1.json()
        order_id = data1["orderId"]

        res2 = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=headers)
        self.assertEqual(res2.status_code, 200, res2.text)
        data2 = res2.json()
        self.assertEqual(data2["orderId"], order_id)
        self.assertTrue(data2["idempotent"])
        self.assertTrue(data2["is_duplicate"])
        self.assertEqual(data2["table_number"], "Dine In")

        db = self.TestingSessionLocal()
        try:
            orders = db.query(Order).filter(Order.idempotency_key == offline_key).all()
            self.assertEqual(len(orders), 1)
            self.assertEqual(len(orders[0].items), 1)
            self.assertLess(abs((orders[0].created_at - outage_time).total_seconds()), 2)
        finally:
            db.close()

    def test_04_nonzero_total_without_items_rejected_with_400(self):
        """Non-zero total with empty cart/items fails with 400 and writes nothing."""
        for bad_payload in (
            {
                "table_number": "takeaway",
                "order_type": "TAKE-AWAY",
                "payment_method": "Cash",
                "cart": [],
                "total_amount": 120.0,
            },
            {
                "table_number": "Dine In",
                "order_type": "DINE-IN",
                "payment_method": "Cash",
                "total_amount": 35.0,
            },
        ):
            res = self.client.post("/api/v1/orders?restaurant_id=1", json=bad_payload, headers=self.headers)
            self.assertEqual(res.status_code, 400, res.text)

        db = self.TestingSessionLocal()
        try:
            self.assertEqual(db.query(Order).count(), 0)
            self.assertEqual(db.query(OrderItem).count(), 0)
            self.assertEqual(db.query(Table).count(), 0)
        finally:
            db.close()

    def test_05_invalid_menu_item_rolls_back_and_returns_400(self):
        """Unknown menu_item_id returns 400 and does not persist Order or Table."""
        payload = {
            "table_number": "T-99",
            "order_type": "DINE-IN",
            "payment_method": "Cash",
            "items": [{"id": 999999, "quantity": 1, "price": 50.0}],
            "total_amount": 50.0,
        }
        res = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=self.headers)
        self.assertEqual(res.status_code, 400, res.text)

        db = self.TestingSessionLocal()
        try:
            self.assertEqual(db.query(Order).count(), 0)
            self.assertEqual(db.query(OrderItem).count(), 0)
            self.assertEqual(db.query(Table).count(), 0)
        finally:
            db.close()

    def test_06_item_insertion_failure_rolls_back_entire_transaction(self):
        """If OrderItem flush fails, Order, Table, and DineInSession changes all roll back."""
        db = self.TestingSessionLocal()
        try:
            table = Table(id=10, restaurant_id=1, table_number="T-10", capacity=4, status="Occupied")
            db.add(table)
            db.flush()
            sess = DineInSession(
                id=10,
                session_uid=f"sess_{uuid.uuid4()}",
                restaurant_id=1,
                table_id=10,
                status="ACTIVE",
                total_amount=100.0,
            )
            db.add(sess)
            db.commit()
        finally:
            db.close()

        from sqlalchemy.orm import Session as SASession

        orig_flush = SASession.flush

        def failing_flush(session_self, objects=None):
            if any(isinstance(obj, OrderItem) for obj in session_self.new):
                raise RuntimeError("Simulated DB failure inserting OrderItem")
            return orig_flush(session_self, objects)

        payload = {
            "table_number": "T-10",
            "order_type": "DINE_IN",
            "payment_method": "Cash",
            "cart": [{"id": 83, "quantity": 1, "price": 120.0}],
            "total_amount": 120.0,
            "customer_phone": "9990001112",
            "customer_name": "Rollback Test",
            "client_order_id": f"ord_{uuid.uuid4()}",
        }

        with patch.object(SASession, "flush", failing_flush):
            res = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=self.headers)

        self.assertEqual(res.status_code, 500, res.text)

        db = self.TestingSessionLocal()
        try:
            self.assertEqual(db.query(Order).count(), 0)
            self.assertEqual(db.query(OrderItem).count(), 0)
            sess_after = db.query(DineInSession).filter(DineInSession.id == 10).first()
            self.assertEqual(sess_after.total_amount, 100.0)
        finally:
            db.close()

    def test_07_idempotency_retry_never_returns_incomplete_order_as_200(self):
        """Retrying an idempotency key for an existing item-less order returns 409, not 200."""
        incomplete_key = f"ord_{uuid.uuid4()}"
        db = self.TestingSessionLocal()
        try:
            orphan = Order(
                restaurant_id=1,
                order_source="CASHIER_POS",
                order_type="TAKE-AWAY",
                status="PENDING",
                payment_status="Paid",
                payment_method="Cash",
                total_amount=120.0,
                bill_no=122,
                idempotency_key=incomplete_key,
                client_order_id=incomplete_key,
            )
            db.add(orphan)
            db.commit()
            orphan_id = orphan.id
        finally:
            db.close()

        payload = {
            "client_order_id": incomplete_key,
            "table_number": "takeaway",
            "order_type": "TAKE-AWAY",
            "payment_method": "Cash",
            "items": [{"id": 83, "quantity": 1, "price": 120.0}],
            "total_amount": 120.0,
        }
        res = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=self.headers)
        self.assertEqual(res.status_code, 409, res.text)

        db = self.TestingSessionLocal()
        try:
            # Must not fabricate missing items on historical incomplete order
            items = db.query(OrderItem).filter(OrderItem.order_id == orphan_id).all()
            self.assertEqual(len(items), 0)
        finally:
            db.close()

    def test_08_invalid_item_quantity_or_price_rejected_with_422(self):
        """Zero/negative quantity or negative price returns 422 instead of HTTP 200."""
        for bad_item in (
            {"id": 549, "quantity": 0, "price": 35.0},
            {"id": 549, "quantity": 1, "price": -5.0},
        ):
            payload = {
                "table_number": "takeaway",
                "order_type": "TAKEAWAY",
                "payment_method": "Cash",
                "items": [bad_item],
                "total_amount": 35.0,
            }
            res = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=self.headers)
            self.assertEqual(res.status_code, 422, res.text)

    def test_09_exact_cashier_dashboard_payload_format(self):
        """Exact payload emitted by MaitreD_cashier_PC CashierDashboard.js saves Order + OrderItems."""
        client_order_id = f"ord_{int(datetime.utcnow().replace(tzinfo=timezone.utc).timestamp() * 1000)}_3i8len"
        ts = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
        headers = {
            **self.headers,
            "Idempotency-Key": client_order_id,
            "X-Client-Action-Id": client_order_id,
            "X-Original-Timestamp": ts,
        }
        payload = {
            "restaurant_id": 1,
            "bill_number": 1,
            "businessDate": "2026-12-02",
            "order_type": "DINE-IN",
            "payment_method": "Cash",
            "is_ac": False,
            "table_number": "Dine In",
            "extra_charges": 0,
            "total_amount": 70.0,
            "items": [
                {
                    "menu_item_id": 549,
                    "name": "Idly (2)",
                    "category_name": "South Indian",
                    "quantity": 2,
                    "price": 35.0,
                }
            ],
            "client_order_id": client_order_id,
            "timestamp": ts,
        }
        res = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=headers)
        self.assertEqual(res.status_code, 200, res.text)
        order_id = res.json()["orderId"]

        db = self.TestingSessionLocal()
        try:
            order = db.query(Order).filter(Order.id == order_id).first()
            self.assertIsNotNone(order)
            self.assertEqual(order.total_amount, 70.0)
            self.assertEqual(len(order.items), 1)
            self.assertEqual(order.items[0].menu_item_id, 549)
            self.assertEqual(order.items[0].quantity, 2)
            self.assertEqual(order.items[0].price, 35.0)
        finally:
            db.close()

    def test_10_orders_date_range_and_reports_items_endpoint(self):
        """GET /api/v1/orders with start_date/end_date and /api/v1/reports/items return item names."""
        payload = {
            "table_number": "takeaway",
            "order_type": "TAKE-AWAY",
            "payment_method": "Cash",
            "items": [
                {"menu_item_id": 549, "quantity": 2, "price": 35.0},
                {"menu_item_id": 83, "quantity": 1, "price": 120.0},
            ],
            "total_amount": 190.0,
        }
        create_res = self.client.post("/api/v1/orders?restaurant_id=1", json=payload, headers=self.headers)
        self.assertEqual(create_res.status_code, 200, create_res.text)

        today_ist = (datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
        orders_res = self.client.get(
            f"/api/v1/orders?restaurant_id=1&start_date={today_ist}&end_date={today_ist}",
            headers=self.headers,
        )
        self.assertEqual(orders_res.status_code, 200, orders_res.text)
        orders_list = orders_res.json()
        self.assertEqual(len(orders_list), 1)
        item_names = sorted(i["name"] for i in orders_list[0]["items"])
        self.assertEqual(item_names, ["Ghee Dosai", "Idly (2)"])

        items_rep = self.client.get(
            f"/api/v1/reports/items?restaurant_id=1&start_date={today_ist}&end_date={today_ist}",
            headers=self.headers,
        )
        self.assertEqual(items_rep.status_code, 200, items_rep.text)
        rep_names = sorted(i["name"] for i in items_rep.json()["items"])
        self.assertEqual(rep_names, ["Ghee Dosai", "Idly (2)"])


if __name__ == "__main__":
    unittest.main()
