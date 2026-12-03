# pyrefly: ignore [missing-import]
from fastapi import APIRouter, Depends, HTTPException
# pyrefly: ignore [missing-import]
from sqlalchemy.orm import Session
from datetime import datetime
# pyrefly: ignore [missing-import]
from ..db import SessionLocal
from ..models.table import Table
from ..schemas.table import TableCreate, TableResponse, TableUpdate
from ..utils.dependencies import get_current_user
from ..utils.roles import require_role, resolve_restaurant_id, require_restaurant_access

router = APIRouter()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# GET all tables
@router.get("/api/v1/tables", response_model=list[TableResponse])
def get_tables(
    restaurant_id: int | None = None,
    user = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    require_role(user, ["HOTEL_ADMIN", "SUPER_ADMIN", "CASHIER", "WAITER"])
    restaurant_id = resolve_restaurant_id(user, restaurant_id)

    query = db.query(Table)
    if restaurant_id is not None:
        query = query.filter(Table.restaurant_id == restaurant_id)

    tables = query.order_by(Table.id).all()
    
    # Find all active orders for the relevant restaurant
    from ..models.order import Order
    active_orders_query = db.query(Order).filter(
        Order.status.notin_(("SERVED", "COMPLETED", "CANCELLED"))
    )
    if restaurant_id is not None:
        active_orders_query = active_orders_query.filter(Order.restaurant_id == restaurant_id)
        
    active_orders = active_orders_query.all()
    active_order_map = {}
    for o in active_orders:
        if o.table_id and str(o.table_id).isdigit():
            active_order_map[int(o.table_id)] = o.id

    result = []
    for t in tables:
        # Find active order
        active_order_id = active_order_map.get(t.id) if getattr(t, "is_active", True) else None
        
        result.append({
            "id": t.id,
            "restaurant_id": t.restaurant_id,
            "table_number": t.table_number,
            "qr_code": t.qr_code,
            "capacity": getattr(t, "capacity", 4) or 4,
            "status": getattr(t, "status", "Vacant") or "Vacant",
            "is_active": getattr(t, "is_active", True),
            "current_order_id": active_order_id,
            "created_at": t.created_at,
        })

    return result

# GET single table
@router.get("/api/v1/tables/{table_id}", response_model=TableResponse)
def get_table(table_id: int, user = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, ["HOTEL_ADMIN", "SUPER_ADMIN", "CASHIER", "WAITER"])

    table = db.query(Table).filter(Table.id == table_id).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    require_restaurant_access(user, table.restaurant_id)
    return table

# POST create table
@router.post("/api/v1/tables", response_model=TableResponse)
def create_table(data: TableCreate, user = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, ["HOTEL_ADMIN", "SUPER_ADMIN"])

    table_data = data.model_dump()
    if user.role == "HOTEL_ADMIN":
        if table_data.get("restaurant_id") is not None and table_data["restaurant_id"] != user.restaurant_id:
            raise HTTPException(
                status_code=403,
                detail=f"Hotel admin can only create tables for restaurant {user.restaurant_id}"
            )
        table_data["restaurant_id"] = user.restaurant_id
    else:
        # SUPER_ADMIN may write to any hotel but must say which one explicitly
        if not table_data.get("restaurant_id"):
            raise HTTPException(status_code=400, detail="restaurant_id is required for SUPER_ADMIN")

    if not table_data.get("qr_code"):
        rest_id = table_data.get("restaurant_id")
        t_num = table_data.get("table_number")
        table_data["qr_code"] = f"?table={t_num}&restaurant_id={rest_id}"

    table = Table(**table_data)
    db.add(table)
    db.commit()
    db.refresh(table)
    return table

# PATCH update table
@router.patch("/api/v1/tables/{table_id}", response_model=TableResponse)
def update_table(table_id: int, data: TableUpdate, user = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, ["HOTEL_ADMIN", "SUPER_ADMIN"])

    table = db.query(Table).filter(Table.id == table_id).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    require_restaurant_access(user, table.restaurant_id)

    update_data = data.model_dump(exclude_unset=True)
    if user.role == "HOTEL_ADMIN" and update_data.get("restaurant_id") is not None and update_data["restaurant_id"] != user.restaurant_id:
        raise HTTPException(
            status_code=403,
            detail=f"Hotel admin cannot move tables to restaurant {update_data['restaurant_id']}"
        )

    if update_data.get("status") == "Vacant":
        from ..models.dine_in_session import DineInSession
        active_unpaid_session = db.query(DineInSession).filter(
            DineInSession.table_id == table.id,
            DineInSession.status == "ACTIVE",
            DineInSession.payment_status != "Paid"
        ).first()
        if active_unpaid_session:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot release Table {table.table_number}. Active Dine-In session {active_unpaid_session.session_uid} is unpaid (Rs. {active_unpaid_session.total_amount}). Settle the bill before releasing the table."
            )

    for key, value in update_data.items():
        setattr(table, key, value)

    db.commit()
    db.refresh(table)
    return table

# DELETE table
@router.delete("/api/v1/tables/{table_id}")
def delete_table(table_id: int, user = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, ["HOTEL_ADMIN", "SUPER_ADMIN"])

    table = db.query(Table).filter(Table.id == table_id).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    require_restaurant_access(user, table.restaurant_id)
    
    from ..models.order import Order
    from ..models.dine_in_session import DineInSession
    from sqlalchemy import text

    # Check if there is an active order for THIS restaurant only (safe text cast for varchar/int column)
    active_order = db.query(Order).filter(
        Order.restaurant_id == table.restaurant_id,
        text("(orders.table_id = :tid_str OR orders.table_id = :tnum)").bindparams(
            tid_str=str(table_id),
            tnum=str(table.table_number)
        ),
        Order.status.notin_(["SERVED", "COMPLETED", "CANCELLED"])
    ).first()
    
    if active_order:
        raise HTTPException(status_code=400, detail="Cannot delete a table that currently has an active order.")
        
    # Detach historical orders ONLY within this table's restaurant
    db.execute(
        text("UPDATE orders SET table_id = NULL WHERE restaurant_id = :rid AND (table_id = :tid_str OR table_id = :tnum)"),
        {"rid": table.restaurant_id, "tid_str": str(table_id), "tnum": str(table.table_number)}
    )

    # Dine-in sessions hold billing history and require a table (NOT NULL FK). Never delete
    # them silently -- ask the user to deactivate the table instead.
    has_sessions = db.query(DineInSession.id).filter(DineInSession.table_id == table_id).first()
    if has_sessions:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This table has dine-in session history and cannot be deleted. Deactivate it instead."
        )

    # Direct SQL delete: db.delete(table) makes the ORM lazy-load Table->Order, which compares
    # an integer id to the VARCHAR orders.table_id column and fails on PostgreSQL.
    db.execute(text("DELETE FROM tables WHERE id = :tid"), {"tid": table_id})
    db.commit()

    return {"message": "Table deleted successfully"}
