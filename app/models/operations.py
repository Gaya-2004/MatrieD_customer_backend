from datetime import datetime, date
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from ..db import Base


class Expense(Base):
    """Restaurant-scoped operating expense record."""
    __tablename__ = "expenses"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), nullable=False, index=True)
    category = Column(String(100), nullable=False, default="General")
    title = Column(String(255), nullable=False)
    amount = Column(Float, nullable=False)
    payment_method = Column(String(50), nullable=False, default="Cash")
    expense_date = Column(Date, nullable=False, default=date.today, index=True)
    notes = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class TaxConfig(Base):
    """Per-restaurant tax configuration."""
    __tablename__ = "tax_configs"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    rate = Column(Float, nullable=False, default=0.0)
    tax_type = Column(String(32), nullable=False, default="GST")
    is_default = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class DiscountConfig(Base):
    """Per-restaurant discount / promo configuration."""
    __tablename__ = "discount_configs"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), nullable=False, index=True)
    code = Column(String(64), nullable=False, index=True)
    description = Column(Text, nullable=True)
    discount_type = Column(String(20), nullable=False, default="PERCENT")  # PERCENT | FLAT
    value = Column(Float, nullable=False, default=0.0)
    min_order_amount = Column(Float, nullable=False, default=0.0)
    max_discount_amount = Column(Float, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    valid_from = Column(DateTime, nullable=True)
    valid_until = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("restaurant_id", "code", name="uq_discount_configs_rest_code"),
    )


class KOTTicket(Base):
    """Per-restaurant Kitchen Order Ticket with isolated token/KOT sequence."""
    __tablename__ = "kot_tickets"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), nullable=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False, index=True)
    kot_number = Column(Integer, nullable=True)
    token_number = Column(Integer, nullable=True)
    status = Column(String(32), default="PENDING", nullable=False)
    notes = Column(Text, nullable=True)
    printed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=True)


class RefundRecord(Base):
    """Per-restaurant order refund record."""
    __tablename__ = "refunds"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), nullable=False, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False, index=True)
    amount = Column(Float, nullable=False)
    reason = Column(Text, nullable=True)
    payment_method = Column(String(50), nullable=False, default="Cash")
    status = Column(String(32), nullable=False, default="COMPLETED")
    processed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class RestaurantCounter(Base):
    """Atomic per-restaurant monotonic counter for bills, branch orders, KOTs, and tokens."""
    __tablename__ = "restaurant_counters"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), nullable=False, index=True)
    counter_type = Column(String(32), nullable=False)  # BILL | ORDER | KOT | TAKEAWAY
    business_date = Column(String(16), nullable=False, default="ALL")
    last_value = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint(
            "restaurant_id", "counter_type", "business_date",
            name="uq_restaurant_counters_key",
        ),
    )
