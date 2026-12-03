from datetime import datetime
from sqlalchemy import text
from sqlalchemy.orm import Session
from ..models.operations import RestaurantCounter


def next_restaurant_counter(
    db: Session,
    restaurant_id: int,
    counter_type: str,
    business_date: str = "ALL",
    min_seed: int = 0,
) -> int:
    """
    Atomically allocate the next per-restaurant sequence number for
    BILL, ORDER, KOT, or TAKEAWAY without cross-restaurant collision.
    """
    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
    bdate = business_date or "ALL"
    seed = int(min_seed or 0)

    if dialect == "postgresql":
        row = db.execute(
            text(
                """
                INSERT INTO restaurant_counters
                    (restaurant_id, counter_type, business_date, last_value, updated_at)
                VALUES
                    (:rid, :ctype, :bdate, :initial_val, NOW())
                ON CONFLICT (restaurant_id, counter_type, business_date)
                DO UPDATE SET
                    last_value = GREATEST(restaurant_counters.last_value, :min_seed) + 1,
                    updated_at = NOW()
                RETURNING last_value
                """
            ),
            {
                "rid": int(restaurant_id),
                "ctype": counter_type,
                "bdate": bdate,
                "initial_val": seed + 1,
                "min_seed": seed,
            },
        ).fetchone()
        return int(row[0])

    counter = (
        db.query(RestaurantCounter)
        .filter(
            RestaurantCounter.restaurant_id == int(restaurant_id),
            RestaurantCounter.counter_type == counter_type,
            RestaurantCounter.business_date == bdate,
        )
        .first()
    )
    if counter is None:
        counter = RestaurantCounter(
            restaurant_id=int(restaurant_id),
            counter_type=counter_type,
            business_date=bdate,
            last_value=seed + 1,
            updated_at=datetime.utcnow(),
        )
        db.add(counter)
        db.flush()
        return int(counter.last_value)

    counter.last_value = max(int(counter.last_value or 0), seed) + 1
    counter.updated_at = datetime.utcnow()
    db.flush()
    return int(counter.last_value)
