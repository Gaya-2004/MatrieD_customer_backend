"""
JWT Middleware for role-based and restaurant-isolated access control
- SUPER_ADMIN: Has access to all restaurants
- HOTEL_ADMIN / MANAGER / ADMIN / CASHIER / WAITER: Strictly isolated to their assigned restaurant_id
"""
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from jose import jwt, JWTError
from ..models.user import User
from ..utils.auth import SECRET_KEY, ALGORITHM


def verify_jwt_token(token: str) -> dict:
    """
    Verify JWT token signature and expiration and extract payload.
    Fail-closed: rejects dummy/unsigned tokens and expired tokens.
    """
    if not token or token.startswith("dummy_token_"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or unsupported authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
            options={"require_exp": True, "verify_exp": True},
        )
        user_id = payload.get("user_id") or payload.get("sub") or payload.get("id")

        if not user_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token: missing user_id",
                headers={"WWW-Authenticate": "Bearer"},
            )

        if "user_id" not in payload:
            payload["user_id"] = user_id

        return payload

    except JWTError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid token: {str(e)}",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_user_from_token(token: str, db: Session) -> User:
    """
    Get authenticated staff User object from JWT token.
    Never falls back to email, role, or arbitrary active users.
    """
    payload = verify_jwt_token(token)

    account_type = payload.get("account_type")
    role_claim = payload.get("role")
    if account_type in ("CUSTOMER", "RIDER") or role_claim in ("CUSTOMER", "RIDER"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Staff authentication required",
        )

    user_id = payload.get("user_id")
    try:
        uid = int(user_id)
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user identifier in token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = db.query(User).filter(User.id == uid).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive or disabled",
        )

    if user.role == "WAITER" and not user.is_approved:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Waiter account is pending approval",
        )

    if user.role != "SUPER_ADMIN":
        if user.restaurant_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"{user.role} must have a restaurant assigned",
            )
        token_rid = payload.get("restaurant_id")
        if token_rid is not None:
            try:
                if int(token_rid) != int(user.restaurant_id):
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Token restaurant assignment mismatch. Please log in again.",
                        headers={"WWW-Authenticate": "Bearer"},
                    )
            except (ValueError, TypeError):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid restaurant claim in token",
                    headers={"WWW-Authenticate": "Bearer"},
                )

    return user


def check_restaurant_access(
    user: User,
    restaurant_id: int,
    require_owner: bool = False,
) -> bool:
    """
    Check if user has access to a specific restaurant.
    - SUPER_ADMIN (with no restaurant pinning): Can access any restaurant.
    - All other staff roles: Strictly limited to their DB-assigned restaurant_id.
    """
    if user.role == "SUPER_ADMIN" and user.restaurant_id is None:
        return True

    if user.role in ["HOTEL_ADMIN", "ADMIN", "MANAGER", "CASHIER", "WAITER"]:
        if user.restaurant_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"{user.role} must have a restaurant assigned",
            )

        if restaurant_id is None or int(user.restaurant_id) != int(restaurant_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: You can only access restaurant {user.restaurant_id}",
            )

        return True

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"Access denied: Role '{user.role}' is not authorized",
    )


def get_user_restaurant_filter(user: User) -> int | None:
    """
    Get the authoritative restaurant_id filter based on user role.
    - SUPER_ADMIN: None (may specify a restaurant filter or view platform-wide)
    - All other staff roles: Strictly user.restaurant_id from DB
    """
    if user.role == "SUPER_ADMIN" and user.restaurant_id is None:
        return None

    if user.restaurant_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{user.role} must have a restaurant assigned",
        )

    return user.restaurant_id
