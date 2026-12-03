# pyrefly: ignore [missing-import]
from sqlalchemy import Column, Integer, String, Text, DateTime, Boolean, UniqueConstraint, ForeignKey
# pyrefly: ignore [missing-import]
from sqlalchemy.orm import relationship
from ..db import Base
from datetime import datetime

class Table(Base):
    __tablename__ = "tables"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), index=True, nullable=True)
    table_number = Column(String, index=True)
    qr_code = Column(Text, nullable=True)
    capacity = Column(Integer, default=4)
    status = Column(String, default="Vacant")
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    orders = relationship("Order", back_populates="table")

    __table_args__ = (
        UniqueConstraint('restaurant_id', 'table_number', name='uix_restaurant_table'),
    )
