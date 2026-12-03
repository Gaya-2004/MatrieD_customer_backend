from fastapi import HTTPException, status
from ..middleware import check_restaurant_access


def require_role(user, allowed_roles: list) -> bool:
    """
    Check if user has one of the allowed roles.
    """
    if user.role not in allowed_roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: Role '{user.role}' is not authorized for this action",
        )

    return True


def require_restaurant_access(user, restaurant_id: int) -> bool:
    """
    Check if user has access to a specific restaurant.
    """
    return check_restaurant_access(user, restaurant_id)


def filter_by_user_restaurant(user, query):
    """
    Apply restaurant filter to a query based on user role.
    - SUPER_ADMIN: No filter (sees all restaurants)
    - Scoped staff roles: Filter strictly by DB user.restaurant_id
    """
    if user.role == "SUPER_ADMIN" and user.restaurant_id is None:
        return query

    if user.restaurant_id is not None:
        return query.filter_by(restaurant_id=user.restaurant_id)

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="User is not assigned to any restaurant",
    )


def resolve_restaurant_id(user, restaurant_id: int | None = None) -> int | None:
    """
    Resolve the effective restaurant_id for the current user from trusted DB user state.

    - SUPER_ADMIN: May pass an explicit restaurant_id or request all restaurants if None.
    - HOTEL_ADMIN, ADMIN, MANAGER, CASHIER, WAITER: Always pinned to their DB-assigned
      restaurant_id; any attempt to supply a different restaurant_id raises 403 Forbidden.
    """
    if user.role == "SUPER_ADMIN" and user.restaurant_id is None:
        return restaurant_id

    if user.role in ["HOTEL_ADMIN", "ADMIN", "MANAGER", "CASHIER", "WAITER"]:
        if user.restaurant_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"{user.role} must have a restaurant assigned",
            )
        if restaurant_id is not None and int(restaurant_id) != int(user.restaurant_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"{user.role} can only access restaurant {user.restaurant_id}",
            )
        return user.restaurant_id

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"Access denied: Role '{user.role}' is not authorized",
    )
