from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, UploadFile, File, Request
import os
import uuid
import shutil
from sqlalchemy.orm import Session
from sqlalchemy import or_
from ..db import SessionLocal
from ..models.menu import MenuItem, MenuCategory, CateringOrderMenu
from ..models.restaurant import Restaurant
from ..schemas.menu import (
    MenuItemCreate,
    MenuItemResponse,
    MenuItemUpdate,
    MenuCategoryCreate,
    MenuCategoryUpdate,
    MenuCategoryResponse,
    CateringOrderMenuCreate,
    CateringOrderMenuResponse,
    CateringOrderMenuUpdate,
)
from ..utils.dependencies import get_current_user
from ..utils.roles import require_role, resolve_restaurant_id, require_restaurant_access

router = APIRouter()

ALLOWED_IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif"}


def _parse_public_restaurant_id(request: Request) -> int | None:
    raw_value = request.query_params.get("restaurant_id")
    if raw_value is None:
        raw_value = request.query_params.get("restaurantId")

    if raw_value is None:
        return None

    normalized = raw_value.strip().lower()
    if normalized in {"", "undefined", "null", "none", "all"}:
        return None

    try:
        return int(normalized)
    except ValueError:
        return None


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Categories (Strictly Restaurant-Scoped) ───────────────────────────────────

@router.get("/api/v1/menu/categories", response_model=list[MenuCategoryResponse])
def get_categories(
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER", "WAITER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    query = db.query(MenuCategory)
    if effective_rid is not None:
        query = query.filter(MenuCategory.restaurant_id == effective_rid)
    elif user.role != "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail="Restaurant context required")

    return query.order_by(MenuCategory.id.asc()).all()


@router.post("/api/v1/menu/categories", response_model=MenuCategoryResponse)
def create_category(
    data: MenuCategoryCreate,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    target_rid = resolve_restaurant_id(user, data.restaurant_id if data.restaurant_id is not None else restaurant_id)
    if not target_rid:
        raise HTTPException(status_code=400, detail="restaurant_id is required")

    rest = db.query(Restaurant).filter(Restaurant.id == target_rid).first()
    if not rest:
        raise HTTPException(status_code=404, detail="Restaurant not found")

    name_clean = (data.name or "").strip()
    if not name_clean:
        raise HTTPException(status_code=400, detail="Category name is required")

    existing = (
        db.query(MenuCategory)
        .filter(
            MenuCategory.restaurant_id == target_rid,
            MenuCategory.name.ilike(name_clean),
        )
        .first()
    )
    if existing:
        raise HTTPException(status_code=400, detail="Category with this name already exists in this restaurant")

    cat = MenuCategory(
        restaurant_id=target_rid,
        name=name_clean,
        description=data.description,
    )
    db.add(cat)
    db.commit()
    db.refresh(cat)
    return cat


@router.patch("/api/v1/menu/categories/{category_id}", response_model=MenuCategoryResponse)
def update_category(
    category_id: int,
    data: MenuCategoryUpdate,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    cat = db.query(MenuCategory).filter(MenuCategory.id == category_id).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")

    require_restaurant_access(user, cat.restaurant_id)

    update_data = data.model_dump(exclude_unset=True)
    if "name" in update_data and update_data["name"] is not None:
        name_clean = update_data["name"].strip()
        if not name_clean:
            raise HTTPException(status_code=400, detail="Category name cannot be empty")
        cat.name = name_clean
    if "description" in update_data:
        cat.description = update_data["description"]

    db.commit()
    db.refresh(cat)
    return cat


@router.delete("/api/v1/menu/categories/{category_id}", status_code=204)
def delete_category(
    category_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    cat = db.query(MenuCategory).filter(MenuCategory.id == category_id).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")

    require_restaurant_access(user, cat.restaurant_id)

    active_items = (
        db.query(MenuItem)
        .filter(
            MenuItem.category_id == category_id,
            MenuItem.restaurant_id == cat.restaurant_id,
            MenuItem.is_deleted == False,
        )
        .count()
    )
    if active_items > 0:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete category with {active_items} active menu item(s). Remove or reassign items first.",
        )

    db.delete(cat)
    db.commit()
    return None


# GET public categories (must be restaurant-scoped)
@router.get("/api/v1/public/menu/categories", response_model=list[MenuCategoryResponse])
def get_public_categories(
    request: Request,
    db: Session = Depends(get_db),
):
    restaurant_id = _parse_public_restaurant_id(request)
    if restaurant_id is None:
        raise HTTPException(status_code=400, detail="restaurant_id query parameter is required")
    return (
        db.query(MenuCategory)
        .filter(MenuCategory.restaurant_id == restaurant_id)
        .order_by(MenuCategory.id.asc())
        .all()
    )


# ── Items (Strictly Restaurant-Scoped) ────────────────────────────────────────

@router.get("/api/v1/menu/items", response_model=list[MenuItemResponse])
def get_items(
    restaurant_id: int | None = None,
    search: str | None = None,
    category_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Get menu items strictly scoped to the authorized restaurant."""
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER", "WAITER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    query = db.query(MenuItem).filter(MenuItem.is_deleted == False)
    if effective_rid is not None:
        query = query.filter(MenuItem.restaurant_id == effective_rid)
    elif user.role != "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail="Restaurant context required")

    if category_id is not None:
        query = query.filter(MenuItem.category_id == category_id)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(MenuItem.name.ilike(pattern), MenuItem.item_code.ilike(pattern))
        )

    return query.order_by(MenuItem.id.asc()).all()


# GET public items (must be restaurant-scoped and available)
@router.get("/api/v1/public/menu/items", response_model=list[MenuItemResponse])
def get_public_items(
    request: Request,
    db: Session = Depends(get_db),
):
    restaurant_id = _parse_public_restaurant_id(request)
    if restaurant_id is None:
        raise HTTPException(status_code=400, detail="restaurant_id query parameter is required")
    return (
        db.query(MenuItem)
        .filter(
            MenuItem.restaurant_id == restaurant_id,
            MenuItem.is_deleted == False,
            MenuItem.is_available == True,
        )
        .order_by(MenuItem.id.asc())
        .all()
    )


def generate_and_update_image(item_id: int, item_name: str, item_description: str):
    db = SessionLocal()
    try:
        from ..utils.image_generator import generate_menu_item_image
        image_url = generate_menu_item_image(item_id, item_name, item_description)
        if image_url:
            item = db.query(MenuItem).filter(MenuItem.id == item_id).first()
            if item:
                item.image_url = image_url
                db.commit()
    except Exception as e:
        print(f"Background task failed: {e}")
    finally:
        db.close()


@router.post("/api/v1/menu/items", response_model=MenuItemResponse)
def create_item(
    data: MenuItemCreate,
    background_tasks: BackgroundTasks,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])

    item_data = data.model_dump()
    target_rid = resolve_restaurant_id(
        user,
        item_data.get("restaurant_id") if item_data.get("restaurant_id") is not None else restaurant_id,
    )
    if not target_rid:
        raise HTTPException(status_code=400, detail="restaurant_id is required")

    rest = db.query(Restaurant).filter(Restaurant.id == target_rid).first()
    if not rest:
        raise HTTPException(status_code=404, detail="Restaurant not found")

    # Enforce category ownership within the same restaurant
    category = (
        db.query(MenuCategory)
        .filter(
            MenuCategory.id == item_data["category_id"],
            MenuCategory.restaurant_id == target_rid,
        )
        .first()
    )
    if not category:
        raise HTTPException(
            status_code=400,
            detail=f"Category {item_data['category_id']} does not belong to restaurant {target_rid}",
        )

    item_data["restaurant_id"] = target_rid
    if item_data.get("food_type") not in (None, "VEG", "NON_VEG"):
        item_data["food_type"] = "VEG"

    item = MenuItem(**item_data)
    db.add(item)
    db.commit()
    db.refresh(item)

    try:
        background_tasks.add_task(generate_and_update_image, item.id, item.name, item.description)
    except Exception:
        pass

    return item


@router.patch("/api/v1/menu/items/{item_id}", response_model=MenuItemResponse)
def update_item(
    item_id: int,
    data: MenuItemUpdate,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update a menu item strictly within its owning restaurant."""
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])

    item = db.query(MenuItem).filter(MenuItem.id == item_id, MenuItem.is_deleted == False).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    require_restaurant_access(user, item.restaurant_id)

    update_data = data.model_dump(exclude_unset=True)
    if "category_id" in update_data and update_data["category_id"] is not None:
        cat = (
            db.query(MenuCategory)
            .filter(
                MenuCategory.id == update_data["category_id"],
                MenuCategory.restaurant_id == item.restaurant_id,
            )
            .first()
        )
        if not cat:
            raise HTTPException(
                status_code=400,
                detail=f"Category {update_data['category_id']} does not belong to restaurant {item.restaurant_id}",
            )

    if "food_type" in update_data and update_data["food_type"] not in (None, "VEG", "NON_VEG"):
        update_data["food_type"] = "VEG"

    for key, value in update_data.items():
        setattr(item, key, value)

    db.commit()
    db.refresh(item)
    return item


@router.post("/api/v1/menu/items/{item_id}/generate-image", response_model=MenuItemResponse)
def generate_image_for_item(
    item_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])

    item = db.query(MenuItem).filter(MenuItem.id == item_id, MenuItem.is_deleted == False).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    require_restaurant_access(user, item.restaurant_id)

    from ..utils.image_generator import generate_menu_item_image
    image_url = generate_menu_item_image(item.id, item.name, item.description)

    if image_url:
        item.image_url = image_url
        db.commit()
        db.refresh(item)
    else:
        raise HTTPException(status_code=500, detail="Failed to generate image")

    return item


@router.delete("/api/v1/menu/items/{item_id}", status_code=204)
def delete_item(
    item_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])

    item = db.query(MenuItem).filter(MenuItem.id == item_id, MenuItem.is_deleted == False).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    require_restaurant_access(user, item.restaurant_id)

    item.is_deleted = True
    db.commit()
    return None


@router.post("/api/v1/menu/upload-image")
def upload_menu_image(
    restaurant_id: int | None = None,
    file: UploadFile = File(...),
    user=Depends(get_current_user),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    target_rid = resolve_restaurant_id(user, restaurant_id)

    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image")

    ext = (file.filename or "").rsplit(".", 1)[-1].lower() if "." in (file.filename or "") else "png"
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported image extension '.{ext}'")

    filename = f"{uuid.uuid4()}.{ext}"
    sub_dir = f"rest_{target_rid}" if target_rid else "shared"

    backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    file_path = os.path.join(backend_dir, "static", "images", sub_dir, filename)
    os.makedirs(os.path.dirname(file_path), exist_ok=True)

    with open(file_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    return {"image_url": f"/static/images/{sub_dir}/{filename}"}


# ── Catering Menus (Restaurant-Owned + Read-Only Shared Templates) ────────────

@router.get("/api/v1/catering", response_model=list[CateringOrderMenuResponse])
def get_catering_menus(
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    query = db.query(CateringOrderMenu)
    if effective_rid is not None:
        query = query.filter(
            or_(
                CateringOrderMenu.restaurant_id == effective_rid,
                CateringOrderMenu.restaurant_id.is_(None),
            )
        )

    return query.all()


@router.post("/api/v1/catering", response_model=CateringOrderMenuResponse)
def create_catering_menu(
    data: CateringOrderMenuCreate,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])

    item_data = data.model_dump()
    if user.role != "SUPER_ADMIN":
        target_rid = resolve_restaurant_id(user, item_data.get("restaurant_id"))
        item_data["restaurant_id"] = target_rid

    valid_cols = {c.name for c in CateringOrderMenu.__table__.columns}
    clean_data = {k: v for k, v in item_data.items() if k in valid_cols}
    item = CateringOrderMenu(**clean_data)
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.patch("/api/v1/catering/{menu_id}", response_model=CateringOrderMenuResponse)
def update_catering_menu(
    menu_id: int,
    data: CateringOrderMenuUpdate,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])

    item = db.query(CateringOrderMenu).filter(CateringOrderMenu.id == menu_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Catering menu not found")

    # Shared templates (restaurant_id IS NULL) are read-only for individual restaurants
    if item.restaurant_id is None:
        if user.role != "SUPER_ADMIN":
            raise HTTPException(
                status_code=403,
                detail="Shared catering templates cannot be edited by individual restaurants.",
            )
    else:
        require_restaurant_access(user, item.restaurant_id)

    update_data = data.model_dump(exclude_unset=True)
    valid_cols = {c.name for c in CateringOrderMenu.__table__.columns}
    for key, value in update_data.items():
        if key in valid_cols and key != "restaurant_id":
            setattr(item, key, value)

    db.commit()
    db.refresh(item)
    return item


@router.delete("/api/v1/catering/{menu_id}", status_code=204)
def delete_catering_menu(
    menu_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])

    item = db.query(CateringOrderMenu).filter(CateringOrderMenu.id == menu_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Catering menu not found")

    if item.restaurant_id is None:
        if user.role != "SUPER_ADMIN":
            raise HTTPException(
                status_code=403,
                detail="Shared catering templates cannot be deleted by individual restaurants.",
            )
    else:
        require_restaurant_access(user, item.restaurant_id)

    db.delete(item)
    db.commit()
    return None
