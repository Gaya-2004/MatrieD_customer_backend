from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from ..db import SessionLocal
from ..models.restaurant import Restaurant
from ..models.user import User
from ..models.table import Table
from ..models.menu import MenuCategory, MenuItem
from ..models.order import Order, OrderItem
from ..models.inventory import InventoryItem
from ..schemas.restaurant import RestaurantResponse, RestaurantCreateRequest, RestaurantUpdateRequest
from ..utils.dependencies import get_current_user
from ..utils.roles import require_role, require_restaurant_access

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("/api/v1/public/restaurants", response_model=list[RestaurantResponse])
def public_restaurants(db: Session = Depends(get_db)):
    """Public restaurant list for signup dropdown."""
    return db.query(Restaurant).all()


@router.get("/api/v1/restaurants", response_model=list[RestaurantResponse])
def list_restaurants(
    restaurant_id: int | None = None,
    user = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    List all restaurants for SUPER_ADMIN, or assigned restaurant for scoped staff roles.
    """
    require_role(user, ["SUPER_ADMIN", "ADMIN", "MANAGER", "HOTEL_ADMIN", "CASHIER"])
    
    from ..models.user import User
    
    if user.role != "SUPER_ADMIN":
        target_id = user.restaurant_id
        if restaurant_id is not None and target_id is not None and int(restaurant_id) != int(target_id):
            raise HTTPException(status_code=403, detail=f"{user.role} can only access restaurant {target_id}")
        restaurants = db.query(Restaurant).filter(Restaurant.id == target_id).all() if target_id else []
    elif restaurant_id is not None:
        restaurants = db.query(Restaurant).filter(Restaurant.id == restaurant_id).all()
    else:
        restaurants = db.query(Restaurant).all()
    result = []
    
    for restaurant in restaurants:
        # Find the manager for this restaurant
        manager = db.query(User).filter(
            User.restaurant_id == restaurant.id,
            User.role == "HOTEL_ADMIN"
        ).first()
        
        manager_name = manager.name if manager else None
        
        from sqlalchemy import func, or_, and_
        stats = db.query(
            func.count(Order.id).label("total_orders"),
            func.sum(Order.total_amount).label("total_revenue")
        ).filter(
            Order.restaurant_id == restaurant.id,
            or_(
                func.lower(Order.payment_status) == "paid",
                and_(
                    or_(Order.payment_status.is_(None), Order.payment_status == ""),
                    Order.status.in_(["SERVED", "COMPLETED"])
                )
            )
        ).first()

        orders_count = stats.total_orders or 0
        total_revenue = stats.total_revenue or 0.0

        result.append(RestaurantResponse(
            id=restaurant.id,
            name=restaurant.name,
            address=restaurant.address,
            phone=restaurant.phone,
            latitude=restaurant.latitude,
            longitude=restaurant.longitude,
            created_at=restaurant.created_at,
            manager_name=manager_name,
            orders=orders_count,
            revenue=total_revenue,
            venues=1
        ))
    
    return result


@router.post("/api/v1/restaurants", response_model=RestaurantResponse)
def create_restaurant(data: RestaurantCreateRequest, user = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, ["SUPER_ADMIN"])

    existing_restaurant = db.query(Restaurant).filter(Restaurant.name == data.name).first()
    if existing_restaurant:
        raise HTTPException(status_code=400, detail="A restaurant with this name already exists")

    restaurant = Restaurant(
        name=data.name,
        address=data.address,
        phone=data.phone,
    )

    db.add(restaurant)
    db.commit()
    db.refresh(restaurant)
    return restaurant


@router.get("/api/v1/restaurants/{restaurant_id}", response_model=RestaurantResponse)
def get_restaurant(restaurant_id: int, user = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, ["SUPER_ADMIN", "ADMIN", "MANAGER", "HOTEL_ADMIN", "CASHIER", "WAITER"])
    restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
    if not restaurant:
        raise HTTPException(status_code=404, detail="Restaurant not found")

    require_restaurant_access(user, restaurant_id)
    return restaurant

@router.patch("/api/v1/restaurants/{restaurant_id}", response_model=RestaurantResponse)
def update_restaurant(restaurant_id: int, data: RestaurantUpdateRequest, user = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, ["SUPER_ADMIN", "ADMIN", "MANAGER", "HOTEL_ADMIN"])
    restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
    if not restaurant:
        raise HTTPException(status_code=404, detail="Restaurant not found")

    require_restaurant_access(user, restaurant_id)

    update_data = data.dict(exclude_unset=True)
    for key, value in update_data.items():
        setattr(restaurant, key, value)

    db.commit()
    db.refresh(restaurant)
    return restaurant

@router.delete("/api/v1/restaurants/{restaurant_id}")
def delete_restaurant(restaurant_id: int, user = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, ["SUPER_ADMIN"])
    restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
    if not restaurant:
        raise HTTPException(status_code=404, detail="Restaurant not found")

    try:
        # Unlink users
        db.query(User).filter(User.restaurant_id == restaurant_id).update({"restaurant_id": None})
        
        # Delete inventory
        db.query(InventoryItem).filter(InventoryItem.restaurant_id == restaurant_id).delete(synchronize_session=False)

        # Delete order items
        order_ids = db.query(Order.id).filter(Order.restaurant_id == restaurant_id).all()
        order_ids = [o[0] for o in order_ids]
        if order_ids:
            db.query(OrderItem).filter(OrderItem.order_id.in_(order_ids)).delete(synchronize_session=False)

        # Delete orders
        db.query(Order).filter(Order.restaurant_id == restaurant_id).delete(synchronize_session=False)

        # Delete menu items
        db.query(MenuItem).filter(MenuItem.restaurant_id == restaurant_id).delete(synchronize_session=False)

        # Delete menu categories
        db.query(MenuCategory).filter(MenuCategory.restaurant_id == restaurant_id).delete(synchronize_session=False)

        # Delete tables
        db.query(Table).filter(Table.restaurant_id == restaurant_id).delete(synchronize_session=False)

        db.delete(restaurant)
        db.commit()
        return {"status": "success", "message": "Restaurant deleted successfully"}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Failed to delete restaurant: {str(e)}")
