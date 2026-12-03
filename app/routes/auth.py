from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Response, Request
from sqlalchemy.orm import Session
from ..db import SessionLocal
from ..models.user import User
from ..models.restaurant import Restaurant
from ..utils.auth import verify_password, create_token, hash_password, SECRET_KEY, ALGORITHM
from ..schemas import (
    LoginRequest,
    SignupRequest,
    ManagerUpdate,
    KDSTerminalLoginRequest,
    CashierCreateRequest,
    CashierUpdateRequest,
    CashierPasswordResetRequest,
)
from ..utils.dependencies import get_current_user
from ..utils.roles import require_role, resolve_restaurant_id, require_restaurant_access

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/api/v1/auth/login")
def login(data: LoginRequest, response: Response, db: Session = Depends(get_db)):
    email_clean = (data.email or "").strip().lower()
    user = db.query(User).filter(User.email.ilike(email_clean)).first()

    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account is inactive or disabled")

    if not verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    # Transparently upgrade legacy SHA-256 hashes to salted bcrypt on login
    if user.password_hash and not (
        user.password_hash.startswith("$2b$") or user.password_hash.startswith("$2a$")
    ):
        user.password_hash = hash_password(data.password)
        db.commit()

    if data.role:
        norm_role = data.role.upper().replace("-", "_").replace(" ", "_")
        if norm_role in ["SUPER_ADMIN", "ADMIN"]:
            if user.role not in ["SUPER_ADMIN", "ADMIN"] or user.restaurant_id is not None:
                raise HTTPException(
                    status_code=403,
                    detail="Super admin login requires a super admin account with no assigned restaurant.",
                )
        elif norm_role in ["HOTEL_ADMIN", "HOTEL_MANAGER", "MANAGER"]:
            if user.role not in ["HOTEL_ADMIN", "MANAGER"] or user.restaurant_id is None:
                raise HTTPException(
                    status_code=403,
                    detail="Hotel manager login requires a hotel manager account assigned to a restaurant.",
                )
        elif norm_role == "CASHIER":
            if user.role != "CASHIER" or user.restaurant_id is None:
                raise HTTPException(
                    status_code=403,
                    detail="Cashier login requires a cashier account assigned to a restaurant.",
                )
        elif norm_role == "WAITER":
            if user.role != "WAITER" or user.restaurant_id is None:
                raise HTTPException(status_code=403, detail="Waiter login requires a waiter account.")
        else:
            raise HTTPException(status_code=400, detail="Invalid login role")

    if user.role != "SUPER_ADMIN" and user.restaurant_id is None:
        raise HTTPException(
            status_code=403,
            detail=f"{user.role} account is not assigned to a restaurant.",
        )

    restaurant = None
    if user.restaurant_id is not None:
        restaurant = db.query(Restaurant).filter(Restaurant.id == user.restaurant_id).first()
        if not restaurant:
            raise HTTPException(status_code=403, detail="Assigned restaurant no longer exists")

    token = create_token(user)

    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        max_age=3600,
        expires=3600,
        secure=False,
        samesite="lax",
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role,
            "restaurant_id": user.restaurant_id,
            "restaurant_name": restaurant.name if restaurant else None,
        },
    }


@router.post("/api/v1/auth/kds-terminal-login")
def kds_terminal_login(
    data: KDSTerminalLoginRequest,
    response: Response,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Issue a 12-hour scoped KDS terminal session token.
    Requires authenticated SUPER_ADMIN or HOTEL_ADMIN/MANAGER of the target restaurant.
    """
    require_role(current_user, ["SUPER_ADMIN", "HOTEL_ADMIN", "MANAGER"])
    target_rid = resolve_restaurant_id(current_user, data.restaurant_id)
    if not target_rid:
        raise HTTPException(status_code=400, detail="restaurant_id is required")

    restaurant = db.query(Restaurant).filter(Restaurant.id == target_rid).first()
    if not restaurant:
        raise HTTPException(status_code=404, detail="Restaurant not found")

    terminal_user = (
        db.query(User)
        .filter(
            User.restaurant_id == restaurant.id,
            User.role.in_(["HOTEL_ADMIN", "MANAGER"]),
            User.is_active == True,
        )
        .first()
    )
    if not terminal_user:
        terminal_user = current_user if current_user.restaurant_id == restaurant.id else None

    if not terminal_user:
        raise HTTPException(
            status_code=400,
            detail="No active manager account exists for this restaurant to bind KDS session.",
        )

    token = create_token(terminal_user, expires_delta=timedelta(hours=12))

    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        max_age=43200,
        expires=43200,
        secure=False,
        samesite="lax",
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": terminal_user.id,
            "name": f"{restaurant.name} Kitchen Display",
            "role": terminal_user.role,
            "restaurant_id": restaurant.id,
            "restaurant_name": restaurant.name,
        },
    }


@router.post("/api/v1/auth/signup")
def signup(
    data: SignupRequest,
    response: Response,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create a staff account. Restricted to authenticated SUPER_ADMIN."""
    require_role(current_user, ["SUPER_ADMIN"])

    email_clean = (data.email or "").strip().lower()
    if not email_clean:
        raise HTTPException(status_code=400, detail="Email is required")

    existing_user = db.query(User).filter(User.email.ilike(email_clean)).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="User with this email already exists")

    role = (data.role or "").upper()
    if role not in ["SUPER_ADMIN", "HOTEL_ADMIN", "MANAGER", "CASHIER"]:
        raise HTTPException(status_code=400, detail="Invalid signup role")

    restaurant_id = data.restaurant_id
    if role in ["HOTEL_ADMIN", "MANAGER", "CASHIER"]:
        if restaurant_id is None:
            raise HTTPException(status_code=400, detail=f"Restaurant selection is required for {role}")
        restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
        if not restaurant:
            raise HTTPException(status_code=404, detail="Selected restaurant not found")
    else:
        restaurant_id = None

    if not data.password or len(data.password.strip()) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")

    new_user = User(
        name=data.name.strip(),
        email=email_clean,
        password_hash=hash_password(data.password),
        role=role,
        restaurant_id=restaurant_id,
        is_active=True,
        is_approved=True,
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    return {
        "status": "success",
        "user": {
            "id": new_user.id,
            "name": new_user.name,
            "email": new_user.email,
            "role": new_user.role,
            "restaurant_id": new_user.restaurant_id,
        },
    }


@router.post("/api/v1/auth/logout")
def logout(response: Response):
    """Logout endpoint - clears the authentication cookie."""
    response.delete_cookie(key="access_token")
    return {"message": "Logged out successfully"}


@router.get("/api/v1/managers")
def get_managers(
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Get managers (HOTEL_ADMIN users) scoped to authorized restaurant(s)."""
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "MANAGER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    query = db.query(User).filter(User.role == "HOTEL_ADMIN")
    if effective_rid is not None:
        query = query.filter(User.restaurant_id == effective_rid)

    managers = query.order_by(User.id.asc()).all()
    rest_map = {r.id: r for r in db.query(Restaurant).all()}

    result = []
    for manager in managers:
        restaurant = rest_map.get(manager.restaurant_id)
        result.append(
            {
                "id": manager.id,
                "name": manager.name,
                "email": manager.email,
                "role": manager.role,
                "is_active": manager.is_active,
                "restaurant_id": manager.restaurant_id,
                "restaurant_name": restaurant.name if restaurant else "Not Assigned",
                "restaurant_phone": restaurant.phone if restaurant else None,
                "created_at": manager.created_at.isoformat() if manager.created_at else None,
            }
        )
    return result


@router.post("/api/v1/managers")
def create_manager(data: SignupRequest, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Create a new manager (HOTEL_ADMIN user)."""
    require_role(user, ["SUPER_ADMIN"])

    email_clean = (data.email or "").strip().lower()
    existing_user = db.query(User).filter(User.email.ilike(email_clean)).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="User with this email already exists")

    if data.restaurant_id is None:
        raise HTTPException(status_code=400, detail="Restaurant selection is required for hotel managers")

    restaurant = db.query(Restaurant).filter(Restaurant.id == data.restaurant_id).first()
    if not restaurant:
        raise HTTPException(status_code=404, detail="Selected restaurant not found")

    if not data.password or len(data.password.strip()) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")

    new_manager = User(
        name=data.name.strip(),
        email=email_clean,
        password_hash=hash_password(data.password),
        role="HOTEL_ADMIN",
        restaurant_id=data.restaurant_id,
        is_active=True,
        is_approved=True,
    )

    db.add(new_manager)
    db.commit()
    db.refresh(new_manager)

    return {"status": "success", "message": "Manager created successfully", "manager_id": new_manager.id}


@router.patch("/api/v1/managers/{manager_id}")
def update_manager(
    manager_id: int,
    data: ManagerUpdate,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update manager details (name, email, restaurant_id, is_active, password)."""
    require_role(user, ["SUPER_ADMIN"])

    manager = db.query(User).filter(User.id == manager_id, User.role == "HOTEL_ADMIN").first()
    if not manager:
        raise HTTPException(status_code=404, detail="Manager not found")

    update_data = data.model_dump(exclude_unset=True)

    if "name" in update_data and update_data["name"] is not None:
        manager.name = update_data["name"].strip()
    if "email" in update_data and update_data["email"]:
        new_email = update_data["email"].strip().lower()
        if new_email != (manager.email or "").lower():
            existing = db.query(User).filter(User.email.ilike(new_email)).first()
            if existing:
                raise HTTPException(status_code=400, detail="Email already registered")
        manager.email = new_email
    if "restaurant_id" in update_data:
        if update_data["restaurant_id"] is None:
            raise HTTPException(status_code=400, detail="Manager must remain assigned to a restaurant")
        rest = db.query(Restaurant).filter(Restaurant.id == update_data["restaurant_id"]).first()
        if not rest:
            raise HTTPException(status_code=404, detail="Target restaurant not found")
        manager.restaurant_id = update_data["restaurant_id"]
    if "is_active" in update_data:
        manager.is_active = update_data["is_active"]
    if "password" in update_data and update_data["password"]:
        if len(update_data["password"].strip()) < 6:
            raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
        manager.password_hash = hash_password(update_data["password"])

    db.commit()
    db.refresh(manager)

    return {"status": "success", "message": "Manager updated successfully"}


@router.delete("/api/v1/managers/{manager_id}")
def delete_manager(manager_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Delete a manager."""
    require_role(user, ["SUPER_ADMIN"])

    manager = db.query(User).filter(User.id == manager_id, User.role == "HOTEL_ADMIN").first()
    if not manager:
        raise HTTPException(status_code=404, detail="Manager not found")

    db.delete(manager)
    db.commit()

    return {"status": "success", "message": "Manager deleted successfully"}


# ── Restaurant-Isolated Cashier Management & Password Reset ───────────────────

@router.get("/api/v1/cashiers")
def list_cashiers(
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List cashier accounts scoped to the authorized restaurant(s)."""
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "MANAGER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    query = db.query(User).filter(User.role == "CASHIER")
    if effective_rid is not None:
        query = query.filter(User.restaurant_id == effective_rid)

    cashiers = query.order_by(User.restaurant_id.asc(), User.id.asc()).all()
    rest_map = {r.id: r for r in db.query(Restaurant).all()}

    return [
        {
            "id": c.id,
            "name": c.name,
            "email": c.email,
            "role": c.role,
            "is_active": c.is_active,
            "restaurant_id": c.restaurant_id,
            "restaurant_name": rest_map[c.restaurant_id].name if c.restaurant_id in rest_map else None,
            "created_at": c.created_at.isoformat() if c.created_at else None,
        }
        for c in cashiers
    ]


@router.post("/api/v1/cashiers")
def create_cashier(
    data: CashierCreateRequest,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create a restaurant-scoped cashier account with a bcrypt-hashed password."""
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "MANAGER"])
    effective_rid = resolve_restaurant_id(user, data.restaurant_id)
    if not effective_rid:
        raise HTTPException(status_code=400, detail="restaurant_id is required for cashier accounts")

    restaurant = db.query(Restaurant).filter(Restaurant.id == effective_rid).first()
    if not restaurant:
        raise HTTPException(status_code=404, detail="Selected restaurant not found")

    email_clean = (data.email or "").strip().lower()
    if not email_clean:
        raise HTTPException(status_code=400, detail="Email is required")

    if db.query(User).filter(User.email.ilike(email_clean)).first():
        raise HTTPException(status_code=400, detail="User with this email already exists")

    if not data.password or len(data.password.strip()) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")

    cashier = User(
        name=(data.name or "").strip() or f"Cashier - {restaurant.name}",
        email=email_clean,
        password_hash=hash_password(data.password),
        role="CASHIER",
        restaurant_id=effective_rid,
        is_active=True,
        is_approved=True,
    )
    db.add(cashier)
    db.commit()
    db.refresh(cashier)

    return {
        "status": "success",
        "cashier": {
            "id": cashier.id,
            "name": cashier.name,
            "email": cashier.email,
            "role": cashier.role,
            "restaurant_id": cashier.restaurant_id,
            "restaurant_name": restaurant.name,
            "is_active": cashier.is_active,
        },
    }


@router.patch("/api/v1/cashiers/{cashier_id}")
def update_cashier(
    cashier_id: int,
    data: CashierUpdateRequest,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update cashier details (scoped strictly to authorized restaurant)."""
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "MANAGER"])

    cashier = db.query(User).filter(User.id == cashier_id, User.role == "CASHIER").first()
    if not cashier:
        raise HTTPException(status_code=404, detail="Cashier not found")

    require_restaurant_access(user, cashier.restaurant_id)
    update_data = data.model_dump(exclude_unset=True)

    if "restaurant_id" in update_data and update_data["restaurant_id"] != cashier.restaurant_id:
        raise HTTPException(
            status_code=403,
            detail="Cashier accounts are permanently assigned to a single restaurant.",
        )

    if "name" in update_data and update_data["name"] is not None:
        cashier.name = update_data["name"].strip()
    if "email" in update_data and update_data["email"]:
        new_email = update_data["email"].strip().lower()
        if new_email != (cashier.email or "").lower():
            if db.query(User).filter(User.email.ilike(new_email)).first():
                raise HTTPException(status_code=400, detail="Email already registered")
            cashier.email = new_email
    if "is_active" in update_data and update_data["is_active"] is not None:
        cashier.is_active = bool(update_data["is_active"])
    if "password" in update_data and update_data["password"]:
        if len(update_data["password"].strip()) < 6:
            raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
        cashier.password_hash = hash_password(update_data["password"])

    db.commit()
    db.refresh(cashier)
    return {"status": "success", "message": "Cashier updated successfully"}


@router.post("/api/v1/cashiers/{cashier_id}/reset-password")
def reset_cashier_password(
    cashier_id: int,
    data: CashierPasswordResetRequest,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Securely set/reset a cashier account password (SUPER_ADMIN or owning HOTEL_ADMIN)."""
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "MANAGER"])

    cashier = db.query(User).filter(User.id == cashier_id, User.role == "CASHIER").first()
    if not cashier:
        raise HTTPException(status_code=404, detail="Cashier not found")

    require_restaurant_access(user, cashier.restaurant_id)

    if not data.password or len(data.password.strip()) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")

    cashier.password_hash = hash_password(data.password)
    db.commit()
    return {"status": "success", "message": f"Password updated for {cashier.email}"}


@router.delete("/api/v1/cashiers/{cashier_id}")
def delete_cashier(
    cashier_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete a cashier account (SUPER_ADMIN or owning HOTEL_ADMIN)."""
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "MANAGER"])

    cashier = db.query(User).filter(User.id == cashier_id, User.role == "CASHIER").first()
    if not cashier:
        raise HTTPException(status_code=404, detail="Cashier not found")

    require_restaurant_access(user, cashier.restaurant_id)
    db.delete(cashier)
    db.commit()
    return {"status": "success", "message": "Cashier deleted successfully"}


@router.get("/api/v1/auth/me")
def get_current_user_info(user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Return profile of currently authenticated user with their assigned restaurant."""
    restaurant = None
    if user.restaurant_id is not None:
        restaurant = db.query(Restaurant).filter(Restaurant.id == user.restaurant_id).first()
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "phone": getattr(user, "phone", None),
        "role": user.role,
        "restaurant_id": user.restaurant_id,
        "restaurant_name": restaurant.name if restaurant else None,
        "is_active": user.is_active,
        "is_approved": getattr(user, "is_approved", None),
    }


@router.post("/api/v1/auth/refresh")
def refresh_token(request: Request, response: Response, db: Session = Depends(get_db)):
    """
    Refresh the access token within a 24h cap from original issuance.
    Fail-closed: rejects dummy tokens, invalid signatures, and non-matching users.
    """
    token = request.cookies.get("access_token")
    if not token:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
        elif auth_header:
            token = auth_header.strip()

    if not token or token.startswith("dummy_token_"):
        raise HTTPException(status_code=401, detail="Invalid or missing token")

    try:
        from jose import jwt, JWTError

        try:
            payload = jwt.decode(
                token,
                SECRET_KEY,
                algorithms=[ALGORITHM],
                options={"verify_exp": False},
            )
        except JWTError as e:
            raise HTTPException(status_code=401, detail=f"Invalid token signature: {str(e)}")

        if payload.get("account_type") in ("CUSTOMER", "RIDER") or payload.get("role") in ("CUSTOMER", "RIDER"):
            raise HTTPException(status_code=403, detail="Staff token required")

        iat = payload.get("iat")
        if not iat or (datetime.utcnow().timestamp() - float(iat)) > 86400:
            raise HTTPException(status_code=401, detail="Session expired. Please log in again.")

        user_id = payload.get("user_id") or payload.get("sub")
        try:
            uid = int(user_id)
        except (ValueError, TypeError):
            raise HTTPException(status_code=401, detail="Invalid user identifier in token")

        user = db.query(User).filter(User.id == uid).first()
        if not user or not user.is_active:
            raise HTTPException(status_code=401, detail="User not found or inactive")

        if user.role == "WAITER" and not user.is_approved:
            raise HTTPException(status_code=403, detail="Account pending approval")

        if user.role != "SUPER_ADMIN" and user.restaurant_id is None:
            raise HTTPException(status_code=403, detail="User has no restaurant assigned")

        new_token = create_token(user)

        response.set_cookie(
            key="access_token",
            value=new_token,
            httponly=True,
            max_age=3600,
            expires=3600,
            secure=False,
            samesite="lax",
        )

        restaurant = None
        if user.restaurant_id is not None:
            restaurant = db.query(Restaurant).filter(Restaurant.id == user.restaurant_id).first()

        return {
            "access_token": new_token,
            "token_type": "bearer",
            "user": {
                "id": user.id,
                "name": user.name,
                "email": user.email,
                "role": user.role,
                "restaurant_id": user.restaurant_id,
                "restaurant_name": restaurant.name if restaurant else None,
                "phone": getattr(user, "phone", None),
                "is_approved": getattr(user, "is_approved", None),
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Could not refresh token: {str(e)}")
