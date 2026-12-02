import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    status,
)
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.rate_limiter import (
    forgot_password_rate_limiter,
    login_rate_limiter,
)
from app.core.redis import revoke_session_in_cache
from app.core.security import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_jti,
    verify_password,
)
from app.models.identity import Role, User, UserSession
from app.schemas.auth import (
    AuthMessageResponse,
    AuthUserSummary,
    ForgotPasswordRequest,
    LoginRequest,
    RefreshTokenRequest,
    TokenResponse,
)
from app.services.email_service import EmailService

router = APIRouter(prefix="/auth", tags=["Authentication"])


def _extract_client_ip(request: Request) -> str:
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(login_rate_limiter)],
)
async def login(
    request: Request,
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """
    Authenticates a user via Employee ID or Email + Password.
    Creates a stateful device session and returns short-lived Access + Refresh JWTs.
    """
    normalized_id = payload.identifier.strip().lower()

    stmt = select(User).where(
        or_(
            func.lower(User.email) == normalized_id,
            func.lower(User.employee_id) == normalized_id,
        )
    )
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    if (
        not user
        or user.is_deleted
        or not user.is_active
        or not verify_password(payload.password, user.hashed_password)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid employee ID/email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    session_id = uuid.uuid4()
    jti = generate_jti()
    permissions = [perm.code for perm in user.role.permissions]

    access_token = create_access_token(
        user_id=str(user.id),
        session_id=str(session_id),
        role=user.role.name,
        plant_location=user.plant_location,
        permissions=permissions,
        must_change_password=user.must_change_password,
    )
    refresh_token, refresh_expires_at = create_refresh_token(
        user_id=str(user.id),
        session_id=str(session_id),
        jti=jti,
    )

    user_agent = request.headers.get("User-Agent", "Unknown")
    new_session = UserSession(
        id=session_id,
        user_id=user.id,
        refresh_token_jti=jti,
        device_name=payload.device_name or user_agent[:120],
        ip_address=_extract_client_ip(request),
        user_agent=user_agent,
        expires_at=refresh_expires_at,
    )
    db.add(new_session)
    await db.commit()

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        must_change_password=user.must_change_password,
        user=AuthUserSummary(
            id=user.id,
            employee_id=user.employee_id,
            email=user.email,
            full_name=user.full_name,
            role=user.role.name,
            plant_location=user.plant_location,
            permissions=permissions,
        ),
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh_tokens(
    request: Request,
    payload: RefreshTokenRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """
    Issues a new Access + Refresh token pair using single-use JTI rotation.
    Detects token replay attacks and revokes all user sessions if a rotated token is reused.
    """
    decoded = decode_token(payload.refresh_token, expected_type="refresh")
    user_uuid = uuid.UUID(decoded["sub"])
    session_uuid = uuid.UUID(decoded["sid"])
    presented_jti = decoded["jti"]

    stmt = select(UserSession).where(UserSession.id == session_uuid)
    result = await db.execute(stmt)
    session = result.scalar_one_or_none()

    if not session or session.user_id != user_uuid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session.",
        )

    # Replay / Theft Detection: if session is already revoked or JTI doesn't match latest
    if session.is_revoked or session.refresh_token_jti != presented_jti:
        active_sessions_stmt = select(UserSession.id).where(
            UserSession.user_id == user_uuid,
            UserSession.is_revoked.is_(False),
        )
        active_ids = (await db.execute(active_sessions_stmt)).scalars().all()

        await db.execute(
            update(UserSession)
            .where(UserSession.user_id == user_uuid)
            .values(is_revoked=True)
        )
        await db.commit()

        for sid in active_ids:
            await revoke_session_in_cache(str(sid), ACCESS_TOKEN_EXPIRE_MINUTES * 60)

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Security alert: Refresh token reuse detected. All active sessions have been revoked.",
        )

    now = datetime.now(timezone.utc)
    if session.expires_at <= now:
        session.is_revoked = True
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token expired. Please log in again.",
        )

    user_stmt = select(User).where(User.id == user_uuid)
    user = (await db.execute(user_stmt)).scalar_one_or_none()
    if not user or user.is_deleted or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive.",
        )

    # Rotate Refresh JTI and issue new token pair
    new_jti = generate_jti()
    permissions = [perm.code for perm in user.role.permissions]

    new_access_token = create_access_token(
        user_id=str(user.id),
        session_id=str(session.id),
        role=user.role.name,
        plant_location=user.plant_location,
        permissions=permissions,
        must_change_password=user.must_change_password,
    )
    new_refresh_token, new_expires_at = create_refresh_token(
        user_id=str(user.id),
        session_id=str(session.id),
        jti=new_jti,
    )

    session.refresh_token_jti = new_jti
    session.expires_at = new_expires_at
    session.last_active_at = now
    session.ip_address = _extract_client_ip(request)
    await db.commit()

    return TokenResponse(
        access_token=new_access_token,
        refresh_token=new_refresh_token,
        expires_in=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        must_change_password=user.must_change_password,
        user=AuthUserSummary(
            id=user.id,
            employee_id=user.employee_id,
            email=user.email,
            full_name=user.full_name,
            role=user.role.name,
            plant_location=user.plant_location,
            permissions=permissions,
        ),
    )


@router.post("/logout", response_model=AuthMessageResponse)
async def logout(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AuthMessageResponse:
    """Revokes the current device session in PostgreSQL and blacklists its Access JWT in Redis."""
    session_id_str: str = request.state.current_session_id
    session_uuid = uuid.UUID(session_id_str)

    await db.execute(
        update(UserSession)
        .where(
            UserSession.id == session_uuid,
            UserSession.user_id == current_user.id,
        )
        .values(is_revoked=True)
    )
    await db.commit()

    await revoke_session_in_cache(session_id_str, ACCESS_TOKEN_EXPIRE_MINUTES * 60)

    return AuthMessageResponse(message="Logged out successfully from current device.")


@router.post("/logout-all", response_model=AuthMessageResponse)
async def logout_all_devices(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AuthMessageResponse:
    """Revokes all active sessions across every device for the authenticated user."""
    active_stmt = select(UserSession.id).where(
        UserSession.user_id == current_user.id,
        UserSession.is_revoked.is_(False),
    )
    active_session_ids = (await db.execute(active_stmt)).scalars().all()

    if active_session_ids:
        await db.execute(
            update(UserSession)
            .where(UserSession.user_id == current_user.id)
            .values(is_revoked=True)
        )
        await db.commit()

        for sid in active_session_ids:
            await revoke_session_in_cache(str(sid), ACCESS_TOKEN_EXPIRE_MINUTES * 60)

    return AuthMessageResponse(
        message="Logged out from all devices.",
        detail=f"Revoked {len(active_session_ids)} active session(s).",
    )


@router.post(
    "/forgot-password",
    response_model=AuthMessageResponse,
    dependencies=[Depends(forgot_password_rate_limiter)],
)
async def request_upline_password_reset(
    payload: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> AuthMessageResponse:
    """
    Flags the user's account for an administrative password reset and dispatches
    an escalation email via Resend to their upline reporting manager (or plant admin).
    """
    normalized_id = payload.identifier.strip().lower()

    stmt = (
        select(User)
        .options(selectinload(User.upline_manager))
        .where(
            or_(
                func.lower(User.email) == normalized_id,
                func.lower(User.employee_id) == normalized_id,
            )
        )
    )
    user = (await db.execute(stmt)).scalar_one_or_none()

    if user and user.is_active and not user.is_deleted:
        now = datetime.now(timezone.utc)
        user.reset_requested = True
        user.reset_requested_at = now
        await db.commit()

        # Resolve escalation recipient: Upline Manager first, fallback to Plant Admin / Super Admin
        recipient: Optional[User] = None
        if (
            user.upline_manager
            and user.upline_manager.is_active
            and not user.upline_manager.is_deleted
        ):
            recipient = user.upline_manager
        else:
            fallback_stmt = (
                select(User)
                .join(Role, User.role_id == Role.id)
                .where(
                    User.is_active.is_(True),
                    User.is_deleted.is_(False),
                    User.id != user.id,
                    Role.name.in_(["ADMIN_1", "SUPER_ADMIN"]),
                    or_(
                        User.plant_location == user.plant_location,
                        User.plant_location == "ALL",
                    ),
                )
                .limit(1)
            )
            recipient = (await db.execute(fallback_stmt)).scalar_one_or_none()

        if recipient:
            background_tasks.add_task(
                EmailService.send_upline_password_reset_alert,
                manager_email=recipient.email,
                manager_name=recipient.full_name,
                subordinate_name=user.full_name,
                subordinate_emp_id=user.employee_id,
                subordinate_email=user.email,
                plant_location=user.plant_location,
                requested_at=now,
                reason=payload.reason,
            )

    # Constant response prevents employee ID / email enumeration
    return AuthMessageResponse(
        message="Password reset request submitted.",
        detail="If an active employee account matches, your upline manager/admin has been notified to issue a temporary password.",
    )