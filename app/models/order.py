# pyrefly: ignore [missing-import]
from sqlalchemy import Column, Integer, String, Float, DateTime, ForeignKey, UniqueConstraint
# pyrefly: ignore [missing-import]
from sqlalchemy.orm import relationship
from ..db import Base
from datetime import datetime
import enum

class OrderStatus(str, enum.Enum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    PREPARING = "PREPARING"
    READY = "READY"
    SERVED = "SERVED"
    CANCELLED = "CANCELLED"

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), index=True, nullable=True)
    table_id = Column(Integer, ForeignKey("tables.id"), index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    status = Column(String, index=True, nullable=True)
    payment_method = Column(String, nullable=True)
    payment_status = Column(String, nullable=True)
    order_type = Column(String, nullable=True)
    total_amount = Column(Float, nullable=True)
    customer_phone = Column(String, nullable=True, index=True)
    customer_name = Column(String, nullable=True)
    discount_amount = Column(Float, nullable=True)
    discount_code = Column(String, nullable=True)
    bill_no = Column(Integer, nullable=True)
    branch_order_id = Column(Integer, nullable=True, index=True)
    
    # Delivery and Advanced Order Fields
    delivery_address_id = Column(Integer, nullable=True)
    delivery_address_snapshot = Column(String, nullable=True)  # JSON stored as text
    delivery_instructions = Column(String, nullable=True)
    delivery_status = Column(String, nullable=True)
    delivery_fee = Column(Float, nullable=True)
    packaging_fee = Column(Float, nullable=True)
    gst_amount = Column(Float, nullable=True)
    tip_amount = Column(Float, nullable=True)
    
    # Dine-In Session linkage (Additive & strictly isolated to Dine-In)
    dine_in_session_id = Column(Integer, ForeignKey("dine_in_sessions.id"), nullable=True, index=True)
    order_source = Column(String(32), default="CUSTOMER_APP", nullable=True)

    # Idempotency & Offline Outage Sync Tracking (per-restaurant unique)
    idempotency_key = Column(String(255), index=True, nullable=True)
    client_order_id = Column(String(255), index=True, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    table = relationship("Table", back_populates="orders")
    items = relationship("OrderItem", back_populates="order")
    dine_in_session = relationship("DineInSession", back_populates="orders")

    __table_args__ = (
        UniqueConstraint("restaurant_id", "idempotency_key", name="uq_orders_rest_idempotency_key"),
        UniqueConstraint("restaurant_id", "client_order_id", name="uq_orders_rest_client_order_id"),
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), index=True, nullable=True)
    order_id = Column(Integer, ForeignKey("orders.id"), index=True)
    menu_item_id = Column(Integer, ForeignKey("menu_items.id"), index=True)
    quantity = Column(Float)
    price = Column(Float)
    status = Column(String, default="PENDING", nullable=True)
    
    order = relationship("Order", back_populates="items")
    menu_item = relationship("MenuItem")
