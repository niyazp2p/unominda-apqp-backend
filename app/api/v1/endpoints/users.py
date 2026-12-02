import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_active_user, get_current_user
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.core.redis import revoke_session_in_cache
from app.core.security import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    get_password_hash,
    verify_password,
)
from app.models.identity import TeamMember, User, UserSession
from app.schemas.user import (
    AccountAnonymizeRequest,
    ChangePasswordRequest,
    UplineManagerSummary,
    UserActionResponse,
    UserProfileResponse,
    UserProfileUpdateRequest,
    UserSessionResponse,
    UserTeamSummary,
)

router = APIRouter(
    prefix="/users",
    tags=["Current User Profile"],
    dependencies=[Depends(api_rate_limiter)],
)


@router.get("/me", response_model=UserProfileResponse)
async def get_my_profile(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserProfileResponse:
    """
    Returns the authenticated user's full profile, RBAC permissions,
    upline manager, and Cross-Functional Team (CFT) memberships.
    """
    stmt = (
        select(User)
        .options(
            selectinload(User.upline_manager),
            selectinload(User.team_memberships).selectinload(TeamMember.team),
        )
        .where(User.id == current_user.id)
    )
    user = (await db.execute(stmt)).scalar_one()

    upline_summary = (
        UplineManagerSummary.model_validate(user.upline_manager)
        if user.upline_manager and not user.upline_manager.is_deleted
        else None
    )

    teams = [
        UserTeamSummary(
            team_id=tm.team.id,
            team_name=tm.team.name,
            plant_location=tm.team.plant_location,
            discipline=tm.discipline,
        )
        for tm in user.team_memberships
        if tm.team and tm.team.is_active
    ]

    permissions = [perm.code for perm in user.role.permissions]

    return UserProfileResponse(
        id=user.id,
        employee_id=user.employee_id,
        email=user.email,
        full_name=user.full_name,
        plant_location=user.plant_location,
        department=user.department,
        avatar_url=user.avatar_url,
        timezone=user.timezone,
        preferences=user.preferences or {},
        role=user.role.name,
        permissions=permissions,
        upline_manager=upline_summary,
        teams=teams,
        must_change_password=user.must_change_password,
        created_at=user.created_at,
    )


@router.patch("/me", response_model=UserProfileResponse)
async def update_my_profile(
    payload: UserProfileUpdateRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> UserProfileResponse:
    """Updates non-sensitive profile details and merges UI preferences."""
    if payload.full_name is not None:
        current_user.full_name = payload.full_name.strip()

    if payload.avatar_url is not None:
        current_user.avatar_url = payload.avatar_url.strip() or None

    if payload.timezone is not None:
        try:
            ZoneInfo(payload.timezone)
        except ZoneInfoNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid IANA timezone: '{payload.timezone}'. Example: 'Asia/Kolkata'.",
            )
        current_user.timezone = payload.timezone

    if payload.preferences is not None:
        merged_prefs = dict(current_user.preferences or {})
        merged_prefs.update(payload.preferences)
        current_user.preferences = merged_prefs

    await db.commit()
    return await get_my_profile(current_user=current_user, db=db)


@router.put("/me/password", response_model=UserActionResponse)
async def change_my_password(
    request: Request,
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserActionResponse:
    """
    Allows an authenticated user (including users issued a temporary password by their
    upline manager) to set a new password. Automatically revokes all other active sessions.
    """
    if not verify_password(payload.old_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )

    if payload.old_password == payload.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from your current password.",
        )

    current_user.hashed_password = get_password_hash(payload.new_password)
    current_user.must_change_password = False
    current_user.reset_requested = False
    current_user.reset_requested_at = None

    current_session_id_str: str = request.state.current_session_id
    current_session_uuid = uuid.UUID(current_session_id_str)

    # Identify all other active device sessions to revoke
    other_sessions_stmt = select(UserSession.id).where(
        UserSession.user_id == current_user.id,
        UserSession.id != current_session_uuid,
        UserSession.is_revoked.is_(False),
    )
    other_session_ids = (await db.execute(other_sessions_stmt)).scalars().all()

    if other_session_ids:
        await db.execute(
            update(UserSession)
            .where(
                UserSession.user_id == current_user.id,
                UserSession.id != current_session_uuid,
            )
            .values(is_revoked=True)
        )

    await db.commit()

    for sid in other_session_ids:
        await revoke_session_in_cache(str(sid), ACCESS_TOKEN_EXPIRE_MINUTES * 60)

    return UserActionResponse(
        message="Password updated successfully.",
        detail=f"Signed out of {len(other_session_ids)} other active device session(s).",
    )


@router.get("/me/sessions", response_model=list[UserSessionResponse])
async def list_my_active_sessions(
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> list[UserSessionResponse]:
    """Lists all active, non-expired device sessions for the authenticated user."""
    now = datetime.now(timezone.utc)
    current_session_id_str: str = request.state.current_session_id

    stmt = (
        select(UserSession)
        .where(
            UserSession.user_id == current_user.id,
            UserSession.is_revoked.is_(False),
            UserSession.expires_at > now,
        )
        .order_by(UserSession.last_active_at.desc())
    )
    sessions = (await db.execute(stmt)).scalars().all()

    return [
        UserSessionResponse(
            id=s.id,
            device_name=s.device_name,
            ip_address=s.ip_address,
            user_agent=s.user_agent,
            is_current=(str(s.id) == current_session_id_str),
            last_active_at=s.last_active_at,
            created_at=s.created_at,
            expires_at=s.expires_at,
        )
        for s in sessions
    ]


@router.delete("/me/sessions/{session_id}", response_model=UserActionResponse)
async def revoke_specific_session(
    session_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> UserActionResponse:
    """Revokes a specific device session in PostgreSQL and blacklists its Access JWT in Redis."""
    stmt = select(UserSession).where(
        UserSession.id == session_id,
        UserSession.user_id == current_user.id,
    )
    session = (await db.execute(stmt)).scalar_one_or_none()

    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found.",
        )

    if not session.is_revoked:
        session.is_revoked = True
        await db.commit()
        await revoke_session_in_cache(str(session.id), ACCESS_TOKEN_EXPIRE_MINUTES * 60)

    return UserActionResponse(
        message="Device session revoked.",
        detail=f"Session {session_id} has been terminated.",
    )


@router.delete("/me", response_model=UserActionResponse)
async def anonymize_my_account(
    payload: AccountAnonymizeRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> UserActionResponse:
    """
    GDPR & India DPDP Act 2023 compliant soft-delete and PII anonymization.
    Scrubs personal identifiers and revokes all active tokens while keeping the primary
    UUID intact so historical APQP Gate sign-offs remain auditable.
    """
    if not verify_password(payload.confirm_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password confirmation failed.",
        )

    anon_token = current_user.id.hex[:12]

    # Scramble all Personally Identifiable Information (PII)
    current_user.full_name = "Deleted User"
    current_user.email = f"deleted_{anon_token}@anonymized.unominda.local"
    current_user.employee_id = f"DEL_{anon_token.upper()}"
    current_user.hashed_password = get_password_hash(uuid.uuid4().hex)
    current_user.avatar_url = None
    current_user.department = None
    current_user.preferences = {}
    current_user.is_deleted = True
    current_user.is_active = False
    current_user.reset_requested = False
    current_user.reset_requested_at = None

    # Revoke all active sessions immediately
    active_stmt = select(UserSession.id).where(
        UserSession.user_id == current_user.id,
        UserSession.is_revoked.is_(False),
    )
    active_session_ids = (await db.execute(active_stmt)).scalars().all()

    await db.execute(
        update(UserSession)
        .where(UserSession.user_id == current_user.id)
        .values(is_revoked=True)
    )
    await db.commit()

    for sid in active_session_ids:
        await revoke_session_in_cache(str(sid), ACCESS_TOKEN_EXPIRE_MINUTES * 60)

    return UserActionResponse(
        message="Account anonymized and deactivated.",
        detail="All personal data has been scrubbed and all active sessions have been terminated.",
    )