import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.main import app
from app.models.restaurant import Restaurant
from app.models.user import User
from app.routes import auth as auth_route
from app.routes import whatsapp as whatsapp_route
from app.utils import dependencies as deps_module
from app.utils.auth import hash_password


class WhatsAppBillTestSuite(unittest.TestCase):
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
        app.dependency_overrides[auth_route.get_db] = override_get_db
        app.dependency_overrides[whatsapp_route.get_db] = override_get_db
        app.dependency_overrides[deps_module.get_db] = override_get_db
        cls.client = TestClient(app)

        db = cls.TestingSessionLocal()
        try:
            db.add_all([
                Restaurant(id=1, name="MaitreD veg and non veg hotel", phone="+91 9597066563", gst_number="33TEST1"),
                Restaurant(id=26, name="Data udipi mugalivakkam", phone="+91 6380696563", gst_number="33TEST2"),
            ])
            pw_hash = hash_password("TestPass@2026")
            db.add_all([
                User(id=201, name="Cashier 1", email="cashier1@maitred.com", password_hash=pw_hash, role="CASHIER", restaurant_id=1, is_active=True, is_approved=True),
                User(id=203, name="Cashier 3", email="cashier3@maitred.com", password_hash=pw_hash, role="CASHIER", restaurant_id=26, is_active=True, is_approved=True),
            ])
            db.commit()
        finally:
            db.close()

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides = cls._prev_overrides
        cls.engine.dispose()

    def test_01_pdf_generation_and_phone_normalization(self):
        self.assertEqual(whatsapp_route.normalize_whatsapp_phone("9876543210"), "919876543210")
        self.assertEqual(whatsapp_route.normalize_whatsapp_phone("09876543210"), "919876543210")
        self.assertEqual(whatsapp_route.normalize_whatsapp_phone("+91 63806 96563"), "916380696563")
        pdf_bytes = whatsapp_route.generate_invoice_pdf_bytes({
            "billNo": 42,
            "orderType": "Takeaway",
            "total": 120.0,
            "items": [{"name": "Ghee Roast", "quantity": 2, "price": 60.0}],
        })
        self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))
        self.assertIn(b"%%EOF", pdf_bytes)

    def test_02_send_bill_bundle_endpoint_isolation_and_meta_payload(self):
        login_res = self.client.post("/api/v1/auth/login", json={"email": "cashier3@maitred.com", "password": "TestPass@2026", "role": "CASHIER"})
        self.assertEqual(login_res.status_code, 200)
        token = login_res.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Cross-restaurant attempt rejected
        cross = self.client.post(
            "/api/v1/whatsapp/send-bill-bundle",
            json={"phone": "9876543210", "restaurant_id": 1, "bill": {"billNo": 5, "total": 50.0, "items": []}},
            headers=headers,
        )
        self.assertEqual(cross.status_code, 403)

        # Valid takeaway bill dispatch
        calls = []

        def fake_post(url, **kwargs):
            calls.append((url, kwargs))
            resp = MagicMock()
            resp.status_code = 200
            resp.content = b'{"id":"media_123"}'
            if url.endswith("/media"):
                resp.json.return_value = {"id": "media_123"}
            else:
                resp.json.return_value = {"messages": [{"id": "wamid.test123"}]}
            return resp

        with patch.dict(os.environ, {
            "WHATSAPP_API_TOKEN": "test_token",
            "WHATSAPP_PHONE_NUMBER_ID": "1499432743245571",
            "WHATSAPP_TEMPLATE_NAME": "data_udipi_reciept",
        }):
            with patch("app.routes.whatsapp.httpx.Client") as mock_client_cls:
                mock_client = MagicMock()
                mock_client.post.side_effect = fake_post
                mock_client_cls.return_value.__enter__.return_value = mock_client

                res = self.client.post(
                    "/api/v1/whatsapp/send-bill-bundle",
                    json={
                        "phone": "9876543210",
                        "bill_number": 105,
                        "bill": {
                            "billNo": 105,
                            "dateShort": "03/12/2026",
                            "orderModeLabel": "Take Away",
                            "paymentMethod": "UPI",
                            "subtotal": 140.0,
                            "total": 140.0,
                            "items": [{"name": "Masala Dosa", "quantity": 2, "price": 70.0}],
                        },
                    },
                    headers=headers,
                )

        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["mediaId"], "media_123")
        self.assertEqual(len(calls), 3)
        tpl_payload = calls[1][1]["json"]
        self.assertEqual(tpl_payload["to"], "919876543210")
        self.assertEqual(tpl_payload["template"]["name"], "data_udipi_reciept")
        self.assertEqual(tpl_payload["template"]["language"]["code"], "en")
        self.assertEqual(tpl_payload["template"]["components"][1]["parameters"][0]["text"], "105")
        self.assertEqual(tpl_payload["template"]["components"][1]["parameters"][2]["text"], "Rs.140.00")


if __name__ == "__main__":
    unittest.main()
