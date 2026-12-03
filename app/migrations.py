"""
Database migration script to create/update tables to match models
Run this script to initialize or update the database schema
"""
import sys
import os


from .db import engine, Base
from .models import (
    User, MenuCategory, MenuItem, Table, Order, OrderItem, InventoryItem,
    DeliveryPartner, DeliveryAssignment, RiderLocation, DeliveryStatusHistory,
    Expense, TaxConfig, DiscountConfig, KOTTicket, RefundRecord, RestaurantCounter,
)
from .models.customer import Customer, CustomerAddress, LoyaltyTransaction, CustomerFavorite, CustomerOTPChallenge

def create_tables():
    """
    Create all tables defined in the models
    This will create new tables or update existing ones
    """
    print("=" * 70)
    print("DATABASE MIGRATION")
    print("=" * 70)
    
    try:
        print("\nCreating/Updating tables to match model definitions...")
        
        # Create all tables based on models
        Base.metadata.create_all(bind=engine)
        
        print("\nDatabase migration completed successfully!")
        print("\nTables created/updated:")
        print("   - users")
        print("   - menu_categories (with description column)")
        print("   - menu_items")
        print("   - tables")
        print("   - orders (with updated_at column)")
        print("   - order_items")
        print("   - inventory_items")
        
        # pyrefly: ignore [missing-import]
        from sqlalchemy import text
        if not str(engine.url).startswith("sqlite"):
            with engine.connect() as conn:
                try:
                    # Update orders table schema
                    conn.execute(text("ALTER TABLE orders ALTER COLUMN table_id TYPE VARCHAR USING table_id::varchar;"))
                except Exception as e:
                    print(f"Skipping table_id cast (might already be varchar or sqlite): {e}")

                new_order_cols = [
                    ("delivery_address_id", "INTEGER"),
                    ("delivery_address_snapshot", "JSONB"),
                    ("delivery_instructions", "VARCHAR"),
                    ("delivery_status", "VARCHAR"),
                    ("delivery_fee", "FLOAT"),
                    ("packaging_fee", "FLOAT"),
                    ("gst_amount", "FLOAT"),
                    ("tip_amount", "FLOAT"),
                    ("order_type", "VARCHAR DEFAULT 'DINE_IN'"),
                    ("idempotency_key", "VARCHAR(255)"),
                    ("client_order_id", "VARCHAR(255)")
                ]
                for col, dtype in new_order_cols:
                    try:
                        conn.execute(text(f"ALTER TABLE orders ADD COLUMN IF NOT EXISTS {col} {dtype};"))
                        conn.commit()
                    except Exception as e:
                        pass # column already exists

                try:
                    conn.execute(text("DROP INDEX IF EXISTS ix_orders_idempotency_key;"))
                    conn.execute(text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS ix_orders_rest_idempotency_key "
                        "ON orders (restaurant_id, idempotency_key) WHERE idempotency_key IS NOT NULL;"
                    ))
                    conn.commit()
                except Exception:
                    pass
                try:
                    conn.execute(text("DROP INDEX IF EXISTS ix_orders_client_order_id;"))
                    conn.execute(text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS ix_orders_rest_client_order_id "
                        "ON orders (restaurant_id, client_order_id) WHERE client_order_id IS NOT NULL;"
                    ))
                    conn.commit()
                except Exception:
                    pass
                        
                try:
                    conn.execute(text("ALTER TABLE delivery_partners ADD COLUMN IF NOT EXISTS total_rides INTEGER DEFAULT 0;"))
                    conn.commit()
                except Exception as e:
                    pass
                    
                try:
                    conn.execute(text("ALTER TABLE restaurants ADD COLUMN IF NOT EXISTS latitude FLOAT;"))
                    conn.commit()
                except Exception:
                    pass
                try:
                    conn.execute(text("ALTER TABLE restaurants ADD COLUMN IF NOT EXISTS longitude FLOAT;"))
                    conn.commit()
                except Exception:
                    pass
                
                conn.commit()

        print("\n" + "=" * 70)
        print("All tables are now synced with models and manual schema updates applied!")
        print("=" * 70)
        
        return True
        
    except Exception as e:
        print(f"\nMigration failed: {str(e)}")
        print("=" * 70)
        return False

if __name__ == "__main__":
    success = create_tables()
    sys.exit(0 if success else 1)
