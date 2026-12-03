"""
Idempotent multi-restaurant isolation migration and cashier provisioning script.
- Adds additive restaurant_id columns, FKs, and indexes.
- Replaces global orders idempotency indexes with per-restaurant composite unique indexes.
- Deterministically backfills restaurant_id on order_items, loyalty_transactions, kot_tickets, payments.
- Seeds per-restaurant bill/order counters and default TaxConfig rows from existing restaurants.
- Provisions cashier1..4@maitred.com mapped to the 4 existing restaurants with bcrypt-hashed passwords.
- Flags any unowned legacy records without guessing.
"""
import secrets
from sqlalchemy import text
from app.db import engine, Base, SessionLocal
from app.models import (
    Restaurant,
    User,
    TaxConfig,
)
from app.utils.auth import hash_password


def run_migration():
    # Ensure all SQLAlchemy models' tables exist
    Base.metadata.create_all(bind=engine)

    is_pg = not str(engine.url).startswith("sqlite")
    if is_pg:
        ddl_statements = [
            # 1. Add restaurant_id columns where missing
            "ALTER TABLE order_items ADD COLUMN IF NOT EXISTS restaurant_id INTEGER REFERENCES restaurants(id);",
            "ALTER TABLE loyalty_transactions ADD COLUMN IF NOT EXISTS restaurant_id INTEGER REFERENCES restaurants(id);",
            "ALTER TABLE customer_favorites ADD COLUMN IF NOT EXISTS restaurant_id INTEGER REFERENCES restaurants(id);",
            "ALTER TABLE payments ADD COLUMN IF NOT EXISTS restaurant_id INTEGER REFERENCES restaurants(id);",
            "ALTER TABLE kot_tickets ADD COLUMN IF NOT EXISTS restaurant_id INTEGER REFERENCES restaurants(id);",
            "ALTER TABLE kot_tickets ADD COLUMN IF NOT EXISTS kot_number INTEGER;",
            "ALTER TABLE kot_tickets ADD COLUMN IF NOT EXISTS token_number INTEGER;",
            "ALTER TABLE kot_tickets ADD COLUMN IF NOT EXISTS notes TEXT;",
            "ALTER TABLE kot_tickets ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT NOW();",

            # 2. Add missing restaurant_id foreign keys safely if not present
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_recipe_ingredients_restaurant_id') THEN
                    ALTER TABLE recipe_ingredients
                    ADD CONSTRAINT fk_recipe_ingredients_restaurant_id
                    FOREIGN KEY (restaurant_id) REFERENCES restaurants(id);
                END IF;
            END $$;
            """,

            # 3. Indexes for restaurant_id isolation queries
            "CREATE INDEX IF NOT EXISTS ix_order_items_restaurant_id ON order_items (restaurant_id);",
            "CREATE INDEX IF NOT EXISTS ix_loyalty_transactions_restaurant_id ON loyalty_transactions (restaurant_id);",
            "CREATE INDEX IF NOT EXISTS ix_customer_favorites_restaurant_id ON customer_favorites (restaurant_id);",
            "CREATE INDEX IF NOT EXISTS ix_payments_restaurant_id ON payments (restaurant_id);",
            "CREATE INDEX IF NOT EXISTS ix_kot_tickets_restaurant_id ON kot_tickets (restaurant_id);",
            "CREATE INDEX IF NOT EXISTS ix_menu_categories_rest_name ON menu_categories (restaurant_id, name);",

            # 4. Drop any global unique constraint on menu_categories.name
            "ALTER TABLE menu_categories DROP CONSTRAINT IF EXISTS menu_categories_name_key;",
            "DROP INDEX IF EXISTS ix_menu_categories_name;",
            "CREATE INDEX IF NOT EXISTS ix_menu_categories_name ON menu_categories (name);",

            # 5. Per-restaurant idempotency unique indexes on orders
            "ALTER TABLE orders DROP CONSTRAINT IF EXISTS orders_idempotency_key_key;",
            "ALTER TABLE orders DROP CONSTRAINT IF EXISTS orders_client_order_id_key;",
            "DROP INDEX IF EXISTS ix_orders_idempotency_key;",
            "DROP INDEX IF EXISTS ix_orders_client_order_id;",
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_orders_rest_idempotency_key ON orders (restaurant_id, idempotency_key) WHERE idempotency_key IS NOT NULL;",
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_orders_rest_client_order_id ON orders (restaurant_id, client_order_id) WHERE client_order_id IS NOT NULL;",

            # 6. Deterministic backfills from orders
            """
            UPDATE order_items oi
            SET restaurant_id = o.restaurant_id
            FROM orders o
            WHERE oi.order_id = o.id AND oi.restaurant_id IS NULL AND o.restaurant_id IS NOT NULL;
            """,
            """
            UPDATE loyalty_transactions lt
            SET restaurant_id = o.restaurant_id
            FROM orders o
            WHERE lt.order_id = o.id AND lt.restaurant_id IS NULL AND o.restaurant_id IS NOT NULL;
            """,
            """
            UPDATE kot_tickets kt
            SET restaurant_id = o.restaurant_id
            FROM orders o
            WHERE kt.order_id = o.id AND kt.restaurant_id IS NULL AND o.restaurant_id IS NOT NULL;
            """,
            """
            UPDATE payments p
            SET restaurant_id = o.restaurant_id
            FROM orders o
            WHERE p.order_id = o.id AND p.restaurant_id IS NULL AND o.restaurant_id IS NOT NULL;
            """,
            """
            UPDATE customer_favorites cf
            SET restaurant_id = mi.restaurant_id
            FROM menu_items mi
            WHERE cf.menu_item_id = mi.id AND cf.restaurant_id IS NULL AND mi.restaurant_id IS NOT NULL;
            """,

            # 7. Seed per-restaurant atomic counters from existing MAX(bill_no) and MAX(branch_order_id)
            """
            INSERT INTO restaurant_counters (restaurant_id, counter_type, business_date, last_value, updated_at)
            SELECT restaurant_id, 'BILL', 'ALL', COALESCE(MAX(bill_no), 0), NOW()
            FROM orders
            WHERE restaurant_id IS NOT NULL
            GROUP BY restaurant_id
            ON CONFLICT (restaurant_id, counter_type, business_date)
            DO UPDATE SET last_value = GREATEST(restaurant_counters.last_value, EXCLUDED.last_value);
            """,
            """
            INSERT INTO restaurant_counters (restaurant_id, counter_type, business_date, last_value, updated_at)
            SELECT restaurant_id, 'ORDER', 'ALL', COALESCE(MAX(branch_order_id), 0), NOW()
            FROM orders
            WHERE restaurant_id IS NOT NULL
            GROUP BY restaurant_id
            ON CONFLICT (restaurant_id, counter_type, business_date)
            DO UPDATE SET last_value = GREATEST(restaurant_counters.last_value, EXCLUDED.last_value);
            """,
        ]

        with engine.begin() as conn:
            for stmt in ddl_statements:
                conn.execute(text(stmt))

    db = SessionLocal()
    try:
        restaurants = db.query(Restaurant).order_by(Restaurant.id.asc()).all()
        print(f"Found {len(restaurants)} restaurants: {[(r.id, r.name) for r in restaurants]}")

        # Seed default TaxConfig per restaurant from Restaurant.tax_rate if none exists
        for r in restaurants:
            existing_tax = db.query(TaxConfig).filter(TaxConfig.restaurant_id == r.id).first()
            if not existing_tax:
                db.add(
                    TaxConfig(
                        restaurant_id=r.id,
                        name="GST",
                        rate=float(r.tax_rate if r.tax_rate is not None else 5.0),
                        tax_type="GST",
                        is_default=True,
                        is_active=True,
                    )
                )

        # Provision cashier1..4@maitred.com mapped 1-to-1 to the 4 existing restaurants
        for idx, r in enumerate(restaurants[:4], start=1):
            email = f"cashier{idx}@maitred.com"
            existing_user = db.query(User).filter(User.email == email).first()
            if not existing_user:
                # Cryptographically random non-default initial password; admin resets via UI/API
                random_pw = secrets.token_urlsafe(18)
                db.add(
                    User(
                        name=f"Cashier - {r.name}",
                        email=email,
                        password_hash=hash_password(random_pw),
                        role="CASHIER",
                        restaurant_id=r.id,
                        is_active=True,
                        is_approved=True,
                    )
                )
                print(f"Created {email} -> restaurant_id={r.id} ({r.name})")
            else:
                if existing_user.restaurant_id != r.id or existing_user.role != "CASHIER":
                    existing_user.restaurant_id = r.id
                    existing_user.role = "CASHIER"
                    print(f"Updated {email} -> restaurant_id={r.id} ({r.name})")
                else:
                    print(f"Verified {email} -> restaurant_id={r.id} ({r.name})")

        db.commit()

        # Report unowned records for manual verification (never guess)
        unowned_inv = db.execute(text("SELECT COUNT(*) FROM inventory_items WHERE restaurant_id IS NULL")).scalar()
        unowned_catering = db.execute(text("SELECT COUNT(*) FROM catering_order_menu WHERE restaurant_id IS NULL")).scalar()
        unowned_waiters = db.execute(text("SELECT id, email, name FROM users WHERE role = 'WAITER' AND restaurant_id IS NULL")).fetchall()
        cross_ing = db.execute(text(
            "SELECT mii.id, mi.restaurant_id AS menu_rid, ii.restaurant_id AS inv_rid "
            "FROM menu_item_ingredients mii "
            "JOIN menu_items mi ON mii.menu_item_id = mi.id "
            "JOIN inventory_items ii ON mii.inventory_item_id = ii.id "
            "WHERE mi.restaurant_id IS DISTINCT FROM ii.restaurant_id"
        )).fetchall()
        print(f"Unowned inventory_items (manual review): {unowned_inv}")
        print(f"Shared catering_order_menu templates (restaurant_id IS NULL): {unowned_catering}")
        print(f"Unassigned waiters (manual review): {unowned_waiters}")
        print(f"Cross-restaurant menu_item_ingredients (manual review): {cross_ing}")
    finally:
        db.close()


if __name__ == "__main__":
    run_migration()
