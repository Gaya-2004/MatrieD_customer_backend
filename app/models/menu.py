# pyrefly: ignore [missing-import]
from sqlalchemy import Column, Integer, String, Float, Boolean, DateTime, Text, ForeignKey, Index
# pyrefly: ignore [missing-import]
from sqlalchemy.orm import relationship
from ..db import Base
from datetime import datetime

class MenuCategory(Base):
    __tablename__ = "menu_categories"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), index=True, nullable=True)
    name = Column(String, index=True)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    items = relationship("MenuItem", back_populates="category")

    __table_args__ = (
        Index("ix_menu_categories_rest_name", "restaurant_id", "name"),
    )


class MenuItem(Base):
    __tablename__ = "menu_items"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, ForeignKey("restaurants.id"), index=True, nullable=True)
    category_id = Column(Integer, ForeignKey("menu_categories.id"), index=True)
    item_code = Column(String, index=True, nullable=True)
    ac_type = Column(String, default="Both")
    # DB constraint chk_menu_items_food_type only allows NULL, 'VEG' or 'NON_VEG'
    food_type = Column(String, nullable=True, default="VEG")
    name = Column(String, index=True)
    description = Column(Text, nullable=True)
    price = Column(Float)
    quantity = Column(Integer, default=0)
    is_available = Column(Boolean, default=True)
    is_deleted = Column(Boolean, default=False)
    image_url = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    category = relationship("MenuCategory", back_populates="items")

class CateringOrderMenu(Base):
    __tablename__ = "catering_order_menu"

    id = Column(Integer, primary_key=True, index=True)
    restaurant_id = Column(Integer, index=True, nullable=True)
    name = Column(String, index=True)
    code = Column(String, index=True, nullable=True)
    price = Column(Float)
    minimum_order_quantity = Column(Integer, default=50)
    is_available = Column(Boolean, default=True)
    category_name = Column(String, index=True, nullable=True)
    item_name = Column(String, index=True, nullable=True)
    customization_group = Column(String, index=True, nullable=True)
    is_swappable = Column(Boolean, default=False)
    is_removable = Column(Boolean, default=False)
    add_price = Column(Float, default=0.0)
    remove_price = Column(Float, default=0.0)
    same_group_replace_price = Column(Float, default=0.0)
    upgrade_group = Column(String, nullable=True)
    upgrade_price = Column(Float, default=0.0)
    display_order = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
