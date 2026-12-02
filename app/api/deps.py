import uuid
from typing import Callable
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.redis import is_session_revoked
from app.core.security import decode_token
from app.models.identity import User

bearer_scheme = HTTPBearer(auto_error=True)

async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """
    Validates Access JWT, verifies session has not been revoked in Redis,
    and loads the active User with Role and Permissions.
    """
    payload = decode_token(credentials.credentials, expected_type="access")
    user_id_str: str = payload["sub"]
    session_id_str: str = payload["sid"]

    # O(1) Redis check for immediate logout / device revocation enforcement
    if await is_session_revoked(session_id_str):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has been revoked. Please log in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        user_uuid = uuid.UUID(user_id_str)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject.",
        )

    stmt = select(User).where(User.id == user_uuid)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    if not user or user.is_deleted or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive or does not exist.",
        )

    # Expose current session_id on request state so password changes keep current device alive
    request.state.current_session_id = session_id_str
    return user


async def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """
    Enforces that users issued a temporary password by their upline manager
    must change it before accessing APQP modules.
    """
    if current_user.must_change_password:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password reset required. Update your password at PUT /api/v1/users/me/password before continuing.",
        )
    return current_user


def require_permission(permission_code: str) -> Callable:
    """
    Dependency factory enforcing granular RBAC capability checks.
    Usage: Depends(require_permission("gate:approve_admin1"))
    """
    async def _permission_guard(
        current_user: User = Depends(get_current_active_user),
    ) -> User:
        if current_user.role.name == "SUPER_ADMIN":
            return current_user

        user_perms = {perm.code for perm in current_user.role.permissions}
        if permission_code not in user_perms:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Required permission: '{permission_code}'.",
            )
        return current_user

    return _permission_guard


def verify_plant_access(user: User, target_plant: str) -> None:
    """
    Enforces plant-level isolation across Uno Minda facilities (e.g., BWL, GUJ, SUK).
    Users with plant_location == 'ALL' or SUPER_ADMIN bypass plant restrictions.
    """
    if user.role.name == "SUPER_ADMIN" or user.plant_location == "ALL":
        return

    if user.plant_location.upper() != target_plant.upper():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Plant boundary violation: User assigned to '{user.plant_location}' cannot access '{target_plant}' resources.",
        )