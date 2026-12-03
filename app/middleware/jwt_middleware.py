"""
JWT Middleware for role-based access control
- SUPER_ADMIN: Has access to all restaurants
- HOTEL_ADMIN: Has access only to their assigned restaurant
"""
from datetime import datetime, timezone
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from jose import jwt, JWTError
from ..models.user import User
from ..models.kds_session import KDSTerminalSession, ensure_kds_session_table
from ..utils.auth import SECRET_KEY, ALGORITHM


def verify_jwt_token(token: str) -> dict:
    """
    Verify JWT token and extract payload.
    Requires a valid signature and `exp` claim.
    """
    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
            options={"require_exp": True},
        )
        user_id = payload.get("user_id") or payload.get("sub") or payload.get("id")

        if not user_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token: missing user_id",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Normalize payload so downstream code can safely rely on user_id
        if "user_id" not in payload:
            payload["user_id"] = user_id

        return payload

    except JWTError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid token: {str(e)}",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_user_from_token(token: str, db: Session, request_device_id: str | None = None) -> User:
    """
    Get user object from JWT token.
    Resolves strictly by exact user_id from the verified JWT and enforces
    is_active, is_approved, and KDS terminal device/branch binding.
    """
    payload = verify_jwt_token(token)

    token_type = payload.get("type")
    if token_type and token_type not in ("access", "kds_terminal"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type",
            headers={"WWW-Authenticate": "Bearer"},
        )

    account_type = payload.get("account_type")
    if account_type in ("CUSTOMER", "RIDER"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Staff access required",
        )

    user_id = payload.get("user_id")
    try:
        user_pk = int(user_id)
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user ID in token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = db.query(User).filter(User.id == user_pk).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.role == "WAITER":
        if user.is_approved is not True:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account pending approval",
            )
    elif user.is_approved is False:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account pending approval",
        )

    # KDS terminal tokens are device-bound, branch-bound, revocable, and scoped to KDS_TERMINAL.
    if account_type == "KDS_TERMINAL" or payload.get("role") == "KDS_TERMINAL":
        token_device_id = (payload.get("device_id") or "").strip()
        token_restaurant_id = payload.get("restaurant_id")
        token_jti = (payload.get("jti") or "").strip()
        if not token_device_id or token_restaurant_id is None or not token_jti:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid KDS terminal token binding",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if request_device_id is not None and request_device_id.strip() != token_device_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="KDS terminal token is bound to a different device",
            )
        if user.role != "SUPER_ADMIN" and user.restaurant_id != token_restaurant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="KDS terminal token branch mismatch",
            )
        ensure_kds_session_table(db)
        kds_session = (
            db.query(KDSTerminalSession)
            .filter(KDSTerminalSession.jti == token_jti)
            .first()
        )
        if not kds_session or kds_session.revoked_at is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="KDS terminal session revoked or invalid",
                headers={"WWW-Authenticate": "Bearer"},
            )
        exp_dt = kds_session.expires_at
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        if exp_dt <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="KDS terminal session expired",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if (
            kds_session.restaurant_id != token_restaurant_id
            or kds_session.device_id != token_device_id
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="KDS terminal session binding mismatch",
            )
        # Expose effective scoped role/branch on a transient view without mutating DB state
        db.expunge(user)
        user.role = "KDS_TERMINAL"
        user.restaurant_id = token_restaurant_id
        user._kds_device_id = token_device_id
        user._kds_jti = token_jti

    return user


def check_restaurant_access(
    user: User, 
    restaurant_id: int, 
    require_owner: bool = False
) -> bool:
    """
    Check if user has access to a specific restaurant.
    Only SUPER_ADMIN has unrestricted cross-restaurant access.
    """
    if user.role == "SUPER_ADMIN":
        return True

    if user.role in ["HOTEL_ADMIN", "ADMIN", "MANAGER", "CASHIER", "WAITER", "KDS_TERMINAL"]:
        if user.restaurant_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"{user.role} must have a restaurant assigned"
            )

        if user.restaurant_id != restaurant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: You can only access restaurant {user.restaurant_id}"
            )

        return True

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"Access denied: Role '{user.role}' is not authorized"
    )


def get_user_restaurant_filter(user: User) -> int | None:
    """
    Get the restaurant_id filter based on user role
    
    Used for querying data - filters results based on user's access level
    
    Args:
        user: User object
        
    Returns:
        int | None: restaurant_id to filter by, or None if SUPER_ADMIN (no filter)
    """
    if user.role == "SUPER_ADMIN":
        # SUPER_ADMIN sees all restaurants (no filter)
        return None
    
    if user.role == "HOTEL_ADMIN":
        # HOTEL_ADMIN sees only their restaurant
        return user.restaurant_id
    
    # Default: restrict access
    return user.restaurant_id