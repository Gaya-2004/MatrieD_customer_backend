import time
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Response, Request
from sqlalchemy.orm import Session
from ..db import SessionLocal
from ..models.user import User
from ..models.kds_session import KDSTerminalSession, ensure_kds_session_table
from ..models.restaurant import Restaurant
from ..utils.auth import verify_password, create_token, create_kds_terminal_token, hash_password
from ..schemas import (
    LoginRequest,
    LoginResponse,
    UserResponse,
    SignupRequest,
    ManagerUpdate,
    KDSTerminalLoginRequest,
    KDSTerminalRevokeRequest,
)
from ..utils.dependencies import get_current_user
from ..utils.roles import require_role, require_restaurant_access

router = APIRouter()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/api/v1/auth/login")
def login(data: LoginRequest, response: Response, db: Session = Depends(get_db)):

    user = db.query(User).filter(User.email == data.email).first()

    if not user:
        raise HTTPException(status_code=401, detail="User not found")

    if not verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid password")

    if not user.is_active:
        raise HTTPException(status_code=401, detail="User account is inactive")

    if user.role == "WAITER":
        if user.is_approved is not True:
            raise HTTPException(status_code=403, detail="Account pending approval")
    elif user.is_approved is False:
        raise HTTPException(status_code=403, detail="Account pending approval")

    if data.role:
        norm_role = data.role.upper().replace("-", "_").replace(" ", "_")
        if norm_role == "SUPER_ADMIN":
            if user.role != "SUPER_ADMIN" or user.restaurant_id is not None:
                raise HTTPException(
                    status_code=403,
                    detail="Super admin login requires a super admin account with no assigned restaurant."
                )
        elif norm_role in ["HOTEL_ADMIN", "HOTEL_MANAGER", "MANAGER", "ADMIN"]:
            if user.role not in ["HOTEL_ADMIN", "MANAGER", "ADMIN"] or user.restaurant_id is None:
                raise HTTPException(
                    status_code=403,
                    detail="Hotel manager login requires a hotel manager account assigned to a restaurant."
                )
        elif norm_role == "CASHIER":
            if user.role != "CASHIER" or user.restaurant_id is None:
                raise HTTPException(
                    status_code=403,
                    detail="Cashier login requires a cashier account assigned to a restaurant."
                )
        elif norm_role == "WAITER":
            if user.role != "WAITER":
                raise HTTPException(status_code=403, detail="Waiter login requires a waiter account.")
        else:
            raise HTTPException(status_code=400, detail="Invalid login role")

    token = create_token(user)

    # Set HTTPOnly cookie for automatic authentication
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        max_age=1800,  # 30 minutes
        expires=1800,
        secure=False,  # Set to True in production with HTTPS
        samesite="lax"
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "name": user.name,
            "role": user.role,
            "restaurant_id": user.restaurant_id
        }
    }


@router.post("/api/v1/auth/kds-terminal-login")
def kds_terminal_login(
    data: KDSTerminalLoginRequest,
    response: Response,
    user = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Issue a short-lived, device-bound, branch-bound KDS terminal session.
    Requires an authenticated SUPER_ADMIN or branch admin/manager for the target restaurant.
    """
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "ADMIN", "MANAGER"])
    require_restaurant_access(user, data.restaurant_id)

    device_id = (data.device_id or "").strip()
    if len(device_id) < 3:
        raise HTTPException(status_code=400, detail="Valid device_id is required")

    restaurant = db.query(Restaurant).filter(Restaurant.id == data.restaurant_id).first()
    if not restaurant:
        raise HTTPException(status_code=404, detail="Restaurant not found")

    ensure_kds_session_table(db)
    token, expires_in, jti, expire = create_kds_terminal_token(user, restaurant.id, device_id)
    session_row = KDSTerminalSession(
        jti=jti,
        user_id=user.id,
        restaurant_id=restaurant.id,
        device_id=device_id,
        expires_at=expire,
    )
    db.add(session_row)
    db.commit()

    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        max_age=expires_in,
        expires=expires_in,
        secure=False,
        samesite="lax"
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "jti": jti,
        "device_id": device_id,
        "user": {
            "id": user.id,
            "name": f"{restaurant.name} Kitchen Display",
            "role": "KDS_TERMINAL",
            "restaurant_id": restaurant.id,
            "restaurant_name": restaurant.name,
            "device_id": device_id,
        }
    }


@router.post("/api/v1/auth/kds-terminal-revoke")
def kds_terminal_revoke(
    data: KDSTerminalRevokeRequest,
    user = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Revoke active KDS terminal session(s) server-side by jti or (restaurant_id + device_id).
    """
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "ADMIN", "MANAGER"])
    ensure_kds_session_table(db)

    query = db.query(KDSTerminalSession).filter(KDSTerminalSession.revoked_at.is_(None))
    if data.jti:
        query = query.filter(KDSTerminalSession.jti == data.jti.strip())
    elif data.restaurant_id is not None and data.device_id:
        require_restaurant_access(user, data.restaurant_id)
        query = query.filter(
            KDSTerminalSession.restaurant_id == data.restaurant_id,
            KDSTerminalSession.device_id == data.device_id.strip(),
        )
    else:
        raise HTTPException(
            status_code=400,
            detail="Provide jti or both restaurant_id and device_id",
        )

    sessions = query.all()
    if not sessions:
        raise HTTPException(status_code=404, detail="No active KDS terminal session found")

    now = datetime.now(timezone.utc)
    for sess in sessions:
        require_restaurant_access(user, sess.restaurant_id)
        sess.revoked_at = now
        sess.revoked_by = user.id

    db.commit()
    return {"revoked_count": len(sessions)}


@router.post("/api/v1/auth/signup")
def signup(data: SignupRequest, response: Response, db: Session = Depends(get_db)):
    # Check if user already exists
    existing_user = db.query(User).filter(User.email == data.email).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="User with this email already exists")

    if data.role not in ["SUPER_ADMIN", "HOTEL_ADMIN", "CASHIER"]:
        raise HTTPException(status_code=400, detail="Invalid signup role")

    if data.role in ["HOTEL_ADMIN", "CASHIER"]:
        if data.restaurant_id is None:
            role_display = "hotel managers" if data.role == "HOTEL_ADMIN" else "cashiers"
            raise HTTPException(status_code=400, detail=f"Restaurant selection is required for {role_display}")
        restaurant = db.query(Restaurant).filter(Restaurant.id == data.restaurant_id).first()
        if not restaurant:
            raise HTTPException(status_code=404, detail="Selected restaurant not found")
    else:
        data.restaurant_id = None

    # Hash the password
    hashed_password = hash_password(data.password)

    # Create new user
    new_user = User(
        name=data.name,
        email=data.email,
        password_hash=hashed_password,
        role=data.role,
        restaurant_id=data.restaurant_id
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    # Create token for the new user
    token = create_token(new_user)

    # Set HTTPOnly cookie for automatic authentication
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        max_age=1800,  # 30 minutes
        expires=1800,
        secure=False,  # Set to True in production with HTTPS
        samesite="lax"
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": new_user.id,
            "name": new_user.name,
            "role": new_user.role,
            "restaurant_id": new_user.restaurant_id
        }
    }


@router.post("/api/v1/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    """
    Logout endpoint - clears the authentication cookie and revokes KDS terminal session if present.
    """
    token = request.cookies.get("access_token")
    if not token:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()
    if token:
        try:
            from jose import jwt
            from ..utils.auth import SECRET_KEY, ALGORITHM
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM], options={"verify_exp": False})
            if (payload.get("account_type") == "KDS_TERMINAL" or payload.get("role") == "KDS_TERMINAL") and payload.get("jti"):
                ensure_kds_session_table(db)
                sess = db.query(KDSTerminalSession).filter(
                    KDSTerminalSession.jti == payload["jti"],
                    KDSTerminalSession.revoked_at.is_(None),
                ).first()
                if sess:
                    sess.revoked_at = datetime.now(timezone.utc)
                    db.commit()
        except Exception:
            pass
    response.delete_cookie(key="access_token")
    return {"message": "Logged out successfully"}


@router.get("/api/v1/managers")
def get_managers(db: Session = Depends(get_db)):
    """
    Get all managers (HOTEL_ADMIN users) with their assigned restaurants
    """
    try:
        managers = db.query(User).filter(User.role == "HOTEL_ADMIN").all()
        
        result = []
        for manager in managers:
            restaurant = None
            if manager.restaurant_id:
                restaurant = db.query(Restaurant).filter(Restaurant.id == manager.restaurant_id).first()
            
            result.append({
                "id": manager.id,
                "name": manager.name,
                "email": manager.email,
                "role": manager.role,
                "is_active": manager.is_active,
                "restaurant_id": manager.restaurant_id,
                "restaurant_name": restaurant.name if restaurant else "Not Assigned",
                "restaurant_phone": restaurant.phone if restaurant else None,
                "created_at": manager.created_at.isoformat() if manager.created_at else None
            })
        
        return result
    except Exception as e:
        print(f"Error fetching managers: {str(e)}")
        raise HTTPException(status_code=500, detail="Unable to fetch managers. Please try again.")

@router.post("/api/v1/managers")
def create_manager(data: SignupRequest, user = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Create a new manager (HOTEL_ADMIN user)
    """
    require_role(user, ["SUPER_ADMIN"])

    existing_user = db.query(User).filter(User.email == data.email).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="User with this email already exists")

    if data.restaurant_id is None:
        raise HTTPException(status_code=400, detail="Restaurant selection is required for hotel managers")
        
    restaurant = db.query(Restaurant).filter(Restaurant.id == data.restaurant_id).first()
    if not restaurant:
        raise HTTPException(status_code=404, detail="Selected restaurant not found")

    hashed_password = hash_password(data.password)

    new_manager = User(
        name=data.name,
        email=data.email,
        password_hash=hashed_password,
        role="HOTEL_ADMIN",
        restaurant_id=data.restaurant_id
    )

    db.add(new_manager)
    db.commit()
    db.refresh(new_manager)

    return {"status": "success", "message": "Manager created successfully", "manager_id": new_manager.id}



@router.patch("/api/v1/managers/{manager_id}")
def update_manager(manager_id: int, data: ManagerUpdate, user = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Update manager details (name, email, restaurant_id, is_active)
    """
    require_role(user, ["SUPER_ADMIN"])

    manager = db.query(User).filter(User.id == manager_id, User.role == "HOTEL_ADMIN").first()
    if not manager:
        raise HTTPException(status_code=404, detail="Manager not found")

    update_data = data.dict(exclude_unset=True)

    if "name" in update_data:
        manager.name = update_data["name"]
    if "email" in update_data:
        # Check if email is being changed and if it already exists
        if update_data["email"] != manager.email:
            existing = db.query(User).filter(User.email == update_data["email"]).first()
            if existing:
                raise HTTPException(status_code=400, detail="Email already registered")
        manager.email = update_data["email"]
    if "restaurant_id" in update_data:
        manager.restaurant_id = update_data["restaurant_id"]
    if "is_active" in update_data:
        manager.is_active = update_data["is_active"]
    if "password" in update_data and update_data["password"]:
        manager.password_hash = hash_password(update_data["password"])

    db.commit()
    db.refresh(manager)

    return {"status": "success", "message": "Manager updated successfully"}


@router.delete("/api/v1/managers/{manager_id}")
def delete_manager(manager_id: int, user = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Delete a manager
    """
    require_role(user, ["SUPER_ADMIN"])

    manager = db.query(User).filter(User.id == manager_id, User.role == "HOTEL_ADMIN").first()
    if not manager:
        raise HTTPException(status_code=404, detail="Manager not found")

    db.delete(manager)
    db.commit()

    return {"status": "success", "message": "Manager deleted successfully"}


@router.get("/api/v1/auth/me")
def get_current_user_info(user = Depends(get_current_user), db: Session = Depends(get_db)):
    """Return profile of currently authenticated user with their assigned restaurant."""
    restaurant = None
    if user.restaurant_id:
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
    Silently refresh the access token if it exists in the cookies or header.
    Even if expired, we decode it and issue a new one if the user is still valid.
    """
    token = None
    auth_header = request.headers.get("Authorization")
    if auth_header:
        if auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()
        else:
            token = auth_header.strip()
    if not token:
        token = request.cookies.get("access_token")
            
    if not token:
        raise HTTPException(status_code=401, detail="No token provided")

    try:
        from jose import jwt
        from ..utils.auth import SECRET_KEY, ALGORITHM, create_token

        # Decode verified signature (allowing expired access token within 24h window until Phase 2 refresh tokens)
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
            options={"verify_exp": False},
        )

        if "exp" not in payload:
            raise HTTPException(status_code=401, detail="Token missing required expiration claim")

        account_type = payload.get("account_type")
        if account_type in ("CUSTOMER", "RIDER", "KDS_TERMINAL") or payload.get("role") == "KDS_TERMINAL":
            raise HTTPException(status_code=403, detail="Token type cannot be refreshed via staff refresh endpoint")

        exp = payload.get("exp")
        try:
            exp_ts = float(exp)
        except (ValueError, TypeError):
            raise HTTPException(status_code=401, detail="Invalid expiration claim in token")

        if time.time() - exp_ts > 86400:
            raise HTTPException(
                status_code=401,
                detail="Token expired more than 24 hours ago; please log in again",
            )

        user_id = payload.get("user_id") or payload.get("sub")
        try:
            user_pk = int(user_id)
        except (ValueError, TypeError):
            raise HTTPException(status_code=401, detail="Invalid user ID in token")

        user = db.query(User).filter(User.id == user_pk).first()

        if not user or not user.is_active:
            raise HTTPException(status_code=401, detail="User not found or inactive")

        if user.role == "WAITER":
            if user.is_approved is not True:
                raise HTTPException(status_code=403, detail="Account pending approval")
        elif user.is_approved is False:
            raise HTTPException(status_code=403, detail="Account pending approval")
            
        # Create new token
        new_token = create_token(user)
        
        # Set new cookie
        response.set_cookie(
            key="access_token",
            value=new_token,
            httponly=True,
            max_age=1800,  # 30 minutes
            expires=1800,
            secure=False,
            samesite="lax"
        )

        restaurant = None
        if user.restaurant_id:
            restaurant = db.query(Restaurant).filter(Restaurant.id == user.restaurant_id).first()
        
        return {
            "access_token": new_token,
            "token_type": "bearer",
            "user": {
                "id": user.id,
                "name": user.name,
                "role": user.role,
                "restaurant_id": user.restaurant_id,
                "restaurant_name": restaurant.name if restaurant else None,
                "phone": getattr(user, "phone", None),
                "is_approved": getattr(user, "is_approved", None),
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Could not refresh token: {str(e)}")