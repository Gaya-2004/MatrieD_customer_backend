# pyrefly: ignore [missing-import]
from fastapi import APIRouter, Depends, HTTPException
# pyrefly: ignore [missing-import]
from sqlalchemy.orm import Session
from ..db import SessionLocal
from ..models.order import Order
from ..models.delivery import DeliveryAssignment
from ..services.delivery_status import update_delivery_status
from ..utils.dependencies import (
    get_current_rider,
    get_current_user,
    get_current_staff_or_rider,
    get_current_authenticated_caller,
)
from ..utils.roles import require_role, require_restaurant_access, resolve_restaurant_id
from ..utils.phone import normalize_phone
# pyrefly: ignore [missing-import]
from pydantic import BaseModel
from datetime import datetime

router = APIRouter(tags=["Delivery Assignments"])

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

class AssignmentCreate(BaseModel):
    order_id: int
    rider_id: int

@router.post("/api/v1/delivery/assignments")
def create_assignment(
    payload: AssignmentCreate,
    user = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "ADMIN", "MANAGER"])
    order = db.query(Order).filter(Order.id == payload.order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    require_restaurant_access(user, order.restaurant_id)

    assignment = db.query(DeliveryAssignment).filter(
        DeliveryAssignment.order_id == payload.order_id,
        DeliveryAssignment.status == "UNASSIGNED"
    ).first()
    
    if assignment:
        assignment.rider_id = payload.rider_id
        assignment.status = "PENDING"
        assignment.assigned_at = datetime.utcnow()
    else:
        assignment = DeliveryAssignment(
            order_id=payload.order_id,
            rider_id=payload.rider_id,
            status="PENDING",
            assigned_at=datetime.utcnow()
        )
        db.add(assignment)
        
    db.commit()
    db.refresh(assignment)
    
    # Use the service to update order and history, transitioning from PENDING to ASSIGNED
    update_delivery_status(db, assignment.id, "ASSIGNED", "Initial Assignment")
    return assignment

@router.get("/api/v1/delivery/orders/available")
def get_available_orders(
    restaurant_id: int | None = None,
    caller: dict = Depends(get_current_staff_or_rider),
    db: Session = Depends(get_db)
):
    from ..models.restaurant import Restaurant
    # Find orders of type Delivery that are CONFIRMED or PREPARING
    # and do NOT have an active DeliveryAssignment
    active_assignments = db.query(DeliveryAssignment.order_id).filter(
        DeliveryAssignment.status.notin_(["CANCELLED", "FAILED", "REJECTED", "UNASSIGNED"])
    ).subquery()

    query = db.query(Order).filter(
        Order.order_type == "DELIVERY",
        Order.status.in_(["PENDING", "CONFIRMED", "PREPARING", "READY"]),
        ~Order.id.in_(active_assignments)
    )
    if caller["type"] == "STAFF":
        staff_user = caller["user"]
        require_role(staff_user, ["SUPER_ADMIN", "HOTEL_ADMIN", "ADMIN", "MANAGER", "CASHIER"])
        eff_rid = resolve_restaurant_id(staff_user, restaurant_id)
        if eff_rid is not None:
            query = query.filter(Order.restaurant_id == eff_rid)

    available_orders = query.order_by(Order.created_at.desc()).all()
    
    result = []
    for o in available_orders:
        snap = o.delivery_address_snapshot or {}
        rest = db.query(Restaurant).filter(Restaurant.id == o.restaurant_id).first()
        result.append({
            "id": o.id,
            "display_id": f"ORD-{str(o.id).zfill(6)}",
            "total_amount": o.total_amount,
            "status": o.status,
            "customer_phone": o.customer_phone,
            "created_at": o.created_at,
            "delivery_address": snap,
            "customer": {
                "name": snap.get("contact_name", "Customer"),
                "phone": snap.get("contact_phone", o.customer_phone),
                "address": snap.get("full_address", "Customer Delivery Address"),
                "latitude": snap.get("latitude"),
                "longitude": snap.get("longitude"),
                "delivery_instructions": o.delivery_instructions or snap.get("delivery_instructions")
            },
            "restaurant": {
                "id": rest.id if rest else 1,
                "name": rest.name if rest else "Restaurant",
                "address": rest.address if rest else "",
                "latitude": rest.latitude if rest and rest.latitude else 13.0418,
                "longitude": rest.longitude if rest and rest.longitude else 80.2341
            },
            "latitude": snap.get("latitude"),
            "longitude": snap.get("longitude"),
            "delivery_instructions": o.delivery_instructions
        })
    return result


@router.get("/api/v1/delivery/orders/{order_id}/assignment")
def get_assignment(
    order_id: int,
    caller: dict = Depends(get_current_authenticated_caller),
    db: Session = Depends(get_db)
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    assignment = db.query(DeliveryAssignment).filter(
        DeliveryAssignment.order_id == order_id
    ).order_by(DeliveryAssignment.id.desc()).first()

    if caller["type"] == "STAFF":
        require_restaurant_access(caller["user"], order.restaurant_id)
    elif caller["type"] == "RIDER":
        if not assignment or assignment.rider_id != caller["rider"].id:
            raise HTTPException(status_code=403, detail="Not authorized to view this assignment")
    elif caller["type"] == "CUSTOMER":
        cust = caller["customer"]
        if normalize_phone(order.customer_phone or "") != normalize_phone(cust.phone or "") and order.user_id != cust.id:
            raise HTTPException(status_code=403, detail="Not authorized to view this assignment")

    if not assignment:
        raise HTTPException(status_code=404, detail="No assignment found for this order")
    return assignment

def check_rider_ownership(db: Session, assignment_id: int, rider_id: int):
    assignment = db.query(DeliveryAssignment).filter(DeliveryAssignment.id == assignment_id).first()
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found")
    if assignment.rider_id != rider_id:
        raise HTTPException(status_code=403, detail="Not authorized to update this assignment")

@router.post("/api/v1/delivery/assignments/{assignment_id}/accept")
def accept_assignment(assignment_id: int, current_rider: dict = Depends(get_current_rider), db: Session = Depends(get_db)):
    check_rider_ownership(db, assignment_id, current_rider.id)
    return update_delivery_status(db, assignment_id, "ACCEPTED")

@router.post("/api/v1/delivery/assignments/{assignment_id}/reject")
def reject_assignment(assignment_id: int, current_rider: dict = Depends(get_current_rider), db: Session = Depends(get_db)):
    check_rider_ownership(db, assignment_id, current_rider.id)
    return update_delivery_status(db, assignment_id, "REJECTED")

@router.post("/api/v1/delivery/assignments/{assignment_id}/going-to-restaurant")
def going_to_restaurant(assignment_id: int, current_rider: dict = Depends(get_current_rider), db: Session = Depends(get_db)):
    check_rider_ownership(db, assignment_id, current_rider.id)
    return update_delivery_status(db, assignment_id, "GOING_TO_RESTAURANT")

@router.post("/api/v1/delivery/assignments/{assignment_id}/arrived-restaurant")
def arrived_restaurant(assignment_id: int, current_rider: dict = Depends(get_current_rider), db: Session = Depends(get_db)):
    check_rider_ownership(db, assignment_id, current_rider.id)
    return update_delivery_status(db, assignment_id, "ARRIVED_AT_RESTAURANT")

@router.post("/api/v1/delivery/assignments/{assignment_id}/pickup")
def pickup(assignment_id: int, current_rider: dict = Depends(get_current_rider), db: Session = Depends(get_db)):
    check_rider_ownership(db, assignment_id, current_rider.id)
    return update_delivery_status(db, assignment_id, "PICKED_UP")

@router.post("/api/v1/delivery/assignments/{assignment_id}/arrived-customer")
def arrived_customer(assignment_id: int, current_rider: dict = Depends(get_current_rider), db: Session = Depends(get_db)):
    check_rider_ownership(db, assignment_id, current_rider.id)
    return update_delivery_status(db, assignment_id, "ARRIVED_AT_CUSTOMER")

# pyrefly: ignore [missing-import]
from pydantic import BaseModel
from typing import Optional

class DeliverPayload(BaseModel):
    distance_km: Optional[float] = None

@router.post("/api/v1/delivery/assignments/{assignment_id}/delivered")
def delivered(assignment_id: int, payload: DeliverPayload = None, current_rider: dict = Depends(get_current_rider), db: Session = Depends(get_db)):
    check_rider_ownership(db, assignment_id, current_rider.id)
    distance_km = payload.distance_km if payload else None
    return update_delivery_status(db, assignment_id, "DELIVERED", distance_km=distance_km)

@router.post("/api/v1/delivery/assignments/{assignment_id}/failed")
def failed(assignment_id: int, current_rider: dict = Depends(get_current_rider), db: Session = Depends(get_db)):
    check_rider_ownership(db, assignment_id, current_rider.id)
    return update_delivery_status(db, assignment_id, "FAILED")

@router.post("/api/v1/delivery/assignments/{assignment_id}/cancel")
def cancel(assignment_id: int, current_rider: dict = Depends(get_current_rider), db: Session = Depends(get_db)):
    check_rider_ownership(db, assignment_id, current_rider.id)
    return update_delivery_status(db, assignment_id, "CANCELLED")
