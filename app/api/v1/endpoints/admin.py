import math
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.core.redis import revoke_session_in_cache
from app.core.security import ACCESS_TOKEN_EXPIRE_MINUTES, get_password_hash
from app.models.audit import AdminAuditLog
from app.models.identity import (
    Permission,
    Role,
    Team,
    TeamMember,
    User,
    UserSession,
)
from app.schemas.admin import (
    AdminHierarchyUpdateRequest,
    AdminResetPasswordRequest,
    AdminUserCreateRequest,
    AdminUserDetailResponse,
    AdminUserRoleAssignRequest,
    AdminUserStatusUpdateRequest,
    AdminUserSummaryOut,
    AuditLogEntryOut,
    CreateRoleRequest,
    PaginatedUsersResponse,
    PermissionOut,
    RoleOut,
    TeamCreateRequest,
    TeamMemberAssignRequest,
    TeamOut,
)
from app.worker.tasks import execute_overdue_sweep

router = APIRouter(
    prefix="/admin",
    tags=["Admin & RBAC Management"],
    dependencies=[Depends(api_rate_limiter)],
)


def _extract_client_ip(request: Request) -> str:
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def _record_audit_log(
    db: AsyncSession,
    actor_id: uuid.UUID,
    target_user_id: Optional[uuid.UUID],
    action: str,
    details: dict,
    ip_address: str,
) -> None:
    log_entry = AdminAuditLog(
        actor_user_id=actor_id,
        target_user_id=target_user_id,
        action=action,
        details=details,
        ip_address=ip_address,
    )
    db.add(log_entry)


async def _revoke_all_user_sessions(db: AsyncSession, user_id: uuid.UUID) -> int:
    active_stmt = select(UserSession.id).where(
        UserSession.user_id == user_id,
        UserSession.is_revoked.is_(False),
    )
    active_sids = (await db.execute(active_stmt)).scalars().all()
    if active_sids:
        await db.execute(
            update(UserSession)
            .where(UserSession.user_id == user_id)
            .values(is_revoked=True)
        )
        for sid in active_sids:
            await revoke_session_in_cache(str(sid), ACCESS_TOKEN_EXPIRE_MINUTES * 60)
    return len(active_sids)


async def _validate_no_hierarchy_cycle(
    db: AsyncSession,
    target_user_id: uuid.UUID,
    proposed_manager_id: uuid.UUID,
) -> None:
    """Prevents self-reporting and circular upline manager graphs."""
    if target_user_id == proposed_manager_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A user cannot be assigned as their own upline manager.",
        )

    visited = {target_user_id}
    cursor_id: Optional[uuid.UUID] = proposed_manager_id

    while cursor_id is not None:
        if cursor_id in visited:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Circular reporting hierarchy detected.",
            )
        visited.add(cursor_id)
        stmt = select(User.upline_manager_id).where(User.id == cursor_id)
        cursor_id = (await db.execute(stmt)).scalar_one_or_none()


def _serialize_user_summary(user: User) -> AdminUserSummaryOut:
    upline_name = (
        user.upline_manager.full_name
        if user.upline_manager and not user.upline_manager.is_deleted
        else None
    )
    return AdminUserSummaryOut(
        id=user.id,
        employee_id=user.employee_id,
        email=user.email,
        full_name=user.full_name,
        plant_location=user.plant_location,
        department=user.department,
        role_id=user.role_id,
        role_name=user.role.name,
        upline_manager_id=user.upline_manager_id,
        upline_manager_name=upline_name,
        is_active=user.is_active,
        is_deleted=user.is_deleted,
        reset_requested=user.reset_requested,
        reset_requested_at=user.reset_requested_at,
        must_change_password=user.must_change_password,
        created_at=user.created_at,
    )


# ---------------------------------------------------------------------------
# User Directory, Onboarding & Detail Inspection
# ---------------------------------------------------------------------------


@router.get("/users", response_model=PaginatedUsersResponse)
async def list_users(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    search: Optional[str] = Query(
        default=None,
        description="Search by employee ID, full name, or email",
    ),
    plant_location: Optional[str] = Query(default=None),
    role_id: Optional[uuid.UUID] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    reset_requested: Optional[bool] = Query(
        default=None,
        description="Filter users awaiting upline password reset",
    ),
    include_deleted: bool = Query(default=False),
    current_admin: User = Depends(require_permission("users:read")),
    db: AsyncSession = Depends(get_db),
) -> PaginatedUsersResponse:
    """Paginated, filterable, and searchable directory of employees."""
    filters = []

    if not include_deleted:
        filters.append(User.is_deleted.is_(False))

    # Plant-level boundary isolation unless admin has ALL plant access
    if current_admin.role.name != "SUPER_ADMIN" and current_admin.plant_location != "ALL":
        filters.append(User.plant_location == current_admin.plant_location)
    elif plant_location:
        filters.append(func.upper(User.plant_location) == plant_location.strip().upper())

    if role_id:
        filters.append(User.role_id == role_id)
    if is_active is not None:
        filters.append(User.is_active.is_(is_active))
    if reset_requested is not None:
        filters.append(User.reset_requested.is_(reset_requested))

    if search and search.strip():
        pattern = f"%{search.strip()}%"
        filters.append(
            or_(
                User.full_name.ilike(pattern),
                User.email.ilike(pattern),
                User.employee_id.ilike(pattern),
            )
        )

    count_stmt = select(func.count(User.id)).where(*filters)
    total = (await db.execute(count_stmt)).scalar_one()

    offset = (page - 1) * page_size
    data_stmt = (
        select(User)
        .options(selectinload(User.upline_manager))
        .where(*filters)
        .order_by(User.reset_requested.desc(), User.created_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    users = (await db.execute(data_stmt)).scalars().all()

    total_pages = max(1, math.ceil(total / page_size))
    return PaginatedUsersResponse(
        items=[_serialize_user_summary(u) for u in users],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get("/users/{user_id}", response_model=AdminUserDetailResponse)
async def get_user_detail(
    user_id: uuid.UUID,
    current_admin: User = Depends(require_permission("users:read")),
    db: AsyncSession = Depends(get_db),
) -> AdminUserDetailResponse:
    """Fetches full profile, RBAC permissions, hierarchy, active session count, and audit logs."""
    stmt = (
        select(User)
        .options(
            selectinload(User.upline_manager),
            selectinload(User.team_memberships).selectinload(TeamMember.team),
        )
        .where(User.id == user_id)
    )
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    verify_plant_access(current_admin, user.plant_location)

    subordinates_count = (
        await db.execute(
            select(func.count(User.id)).where(
                User.upline_manager_id == user.id,
                User.is_deleted.is_(False),
            )
        )
    ).scalar_one()

    now = datetime.now(timezone.utc)
    active_sessions_count = (
        await db.execute(
            select(func.count(UserSession.id)).where(
                UserSession.user_id == user.id,
                UserSession.is_revoked.is_(False),
                UserSession.expires_at > now,
            )
        )
    ).scalar_one()

    logs_stmt = (
        select(AdminAuditLog)
        .options(selectinload(AdminAuditLog.actor))
        .where(AdminAuditLog.target_user_id == user.id)
        .order_by(AdminAuditLog.created_at.desc())
        .limit(50)
    )
    raw_logs = (await db.execute(logs_stmt)).scalars().all()

    audit_logs = [
        AuditLogEntryOut(
            id=log.id,
            action=log.action,
            actor_name=log.actor.full_name if log.actor else "System",
            actor_employee_id=log.actor.employee_id if log.actor else None,
            details=log.details or {},
            ip_address=log.ip_address,
            created_at=log.created_at,
        )
        for log in raw_logs
    ]

    teams = [
        {
            "team_id": str(tm.team.id),
            "team_name": tm.team.name,
            "plant_location": tm.team.plant_location,
            "discipline": tm.discipline,
        }
        for tm in user.team_memberships
        if tm.team and tm.team.is_active
    ]

    summary = _serialize_user_summary(user)
    return AdminUserDetailResponse(
        **summary.model_dump(),
        timezone=user.timezone,
        permissions=[p.code for p in user.role.permissions],
        subordinates_count=subordinates_count,
        active_sessions_count=active_sessions_count,
        teams=teams,
        audit_logs=audit_logs,
    )


@router.post(
    "/users",
    response_model=AdminUserSummaryOut,
    status_code=status.HTTP_201_CREATED,
)
async def onboard_user(
    request: Request,
    payload: AdminUserCreateRequest,
    current_admin: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> AdminUserSummaryOut:
    """Creates a new employee account, assigns RBAC role, plant, and upline manager."""
    normalized_plant = payload.plant_location.strip().upper()
    verify_plant_access(current_admin, normalized_plant)

    dup_stmt = select(User).where(
        or_(
            func.lower(User.email) == payload.email.lower(),
            func.lower(User.employee_id) == payload.employee_id.strip().lower(),
        )
    )
    if (await db.execute(dup_stmt)).scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this employee_id or email already exists.",
        )

    role = (await db.execute(select(Role).where(Role.id == payload.role_id))).scalar_one_or_none()
    if not role:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target role not found.")

    if role.name == "SUPER_ADMIN" and current_admin.role.name != "SUPER_ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a SUPER_ADMIN can assign the SUPER_ADMIN role.",
        )

    if payload.upline_manager_id:
        mgr = (
            await db.execute(select(User).where(User.id == payload.upline_manager_id))
        ).scalar_one_or_none()
        if not mgr or mgr.is_deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Assigned upline manager not found.",
            )

    new_user = User(
        employee_id=payload.employee_id.strip().upper(),
        email=payload.email.lower(),
        full_name=payload.full_name.strip(),
        hashed_password=get_password_hash(payload.temporary_password),
        plant_location=normalized_plant,
        department=payload.department.strip() if payload.department else None,
        role_id=role.id,
        upline_manager_id=payload.upline_manager_id,
        must_change_password=True,
    )
    db.add(new_user)
    await db.flush()

    await _record_audit_log(
        db=db,
        actor_id=current_admin.id,
        target_user_id=new_user.id,
        action="USER_ONBOARDED",
        details={
            "role": role.name,
            "plant_location": normalized_plant,
            "upline_manager_id": str(payload.upline_manager_id) if payload.upline_manager_id else None,
        },
        ip_address=_extract_client_ip(request),
    )
    await db.commit()

    refreshed = (
        await db.execute(
            select(User).options(selectinload(User.upline_manager)).where(User.id == new_user.id)
        )
    ).scalar_one()
    return _serialize_user_summary(refreshed)


# ---------------------------------------------------------------------------
# Status, Role Assignment, Hierarchy & Upline Password Reset Fulfillment
# ---------------------------------------------------------------------------


@router.patch("/users/{user_id}/status", response_model=AdminUserSummaryOut)
async def update_user_status(
    request: Request,
    user_id: uuid.UUID,
    payload: AdminUserStatusUpdateRequest,
    current_admin: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> AdminUserSummaryOut:
    """
    Activates, suspends, or bans a user (is_active: bool).
    Suspending immediately revokes all PostgreSQL sessions and blacklists JWTs in Redis.
    """
    if user_id == current_admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Administrators cannot suspend their own account.",
        )

    stmt = select(User).options(selectinload(User.upline_manager)).where(User.id == user_id)
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user or user.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    verify_plant_access(current_admin, user.plant_location)

    previous_status = user.is_active
    user.is_active = payload.is_active
    revoked_count = 0
    if not payload.is_active:
        revoked_count = await _revoke_all_user_sessions(db, user.id)

    await _record_audit_log(
        db=db,
        actor_id=current_admin.id,
        target_user_id=user.id,
        action="USER_STATUS_UPDATED",
        details={
            "previous_is_active": previous_status,
            "new_is_active": payload.is_active,
            "revoked_sessions": revoked_count,
            "reason": payload.reason,
        },
        ip_address=_extract_client_ip(request),
    )
    await db.commit()
    return _serialize_user_summary(user)


@router.put("/users/{user_id}/roles", response_model=AdminUserSummaryOut)
async def assign_or_revoke_user_role(
    request: Request,
    user_id: uuid.UUID,
    payload: AdminUserRoleAssignRequest,
    current_admin: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> AdminUserSummaryOut:
    """Assigns or updates a user's RBAC role (e.g., ADMIN_1, REVIEWER_NPC, DESIGN_ENGINEER, MANAGEMENT)."""
    stmt = select(User).options(selectinload(User.upline_manager)).where(User.id == user_id)
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user or user.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    verify_plant_access(current_admin, user.plant_location)

    new_role = (await db.execute(select(Role).where(Role.id == payload.role_id))).scalar_one_or_none()
    if not new_role:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target role not found.")

    if new_role.name == "SUPER_ADMIN" and current_admin.role.name != "SUPER_ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a SUPER_ADMIN can grant SUPER_ADMIN privileges.",
        )

    old_role_name = user.role.name
    user.role_id = new_role.id
    user.role = new_role

    await _record_audit_log(
        db=db,
        actor_id=current_admin.id,
        target_user_id=user.id,
        action="USER_ROLE_UPDATED",
        details={
            "previous_role": old_role_name,
            "new_role": new_role.name,
            "reason": payload.reason,
        },
        ip_address=_extract_client_ip(request),
    )
    await db.commit()
    return _serialize_user_summary(user)


@router.patch("/users/{user_id}/hierarchy", response_model=AdminUserSummaryOut)
async def update_user_hierarchy(
    request: Request,
    user_id: uuid.UUID,
    payload: AdminHierarchyUpdateRequest,
    current_admin: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> AdminUserSummaryOut:
    """Reassigns a user's upline reporting manager, plant location, or department."""
    stmt = select(User).options(selectinload(User.upline_manager)).where(User.id == user_id)
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user or user.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    verify_plant_access(current_admin, user.plant_location)

    if "upline_manager_id" in payload.model_fields_set:
        if payload.upline_manager_id is not None:
            mgr = (
                await db.execute(select(User).where(User.id == payload.upline_manager_id))
            ).scalar_one_or_none()
            if not mgr or mgr.is_deleted:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Target upline manager not found.",
                )
            await _validate_no_hierarchy_cycle(db, user.id, payload.upline_manager_id)
        user.upline_manager_id = payload.upline_manager_id

    if payload.plant_location is not None:
        new_plant = payload.plant_location.strip().upper()
        verify_plant_access(current_admin, new_plant)
        user.plant_location = new_plant

    if payload.department is not None:
        user.department = payload.department.strip() or None

    await _record_audit_log(
        db=db,
        actor_id=current_admin.id,
        target_user_id=user.id,
        action="USER_HIERARCHY_UPDATED",
        details={
            "upline_manager_id": str(user.upline_manager_id) if user.upline_manager_id else None,
            "plant_location": user.plant_location,
            "department": user.department,
        },
        ip_address=_extract_client_ip(request),
    )
    await db.commit()

    refreshed = (
        await db.execute(
            select(User).options(selectinload(User.upline_manager)).where(User.id == user.id)
        )
    ).scalar_one()
    return _serialize_user_summary(refreshed)


@router.post("/users/{user_id}/reset-password", response_model=AdminUserSummaryOut)
async def admin_reset_subordinate_password(
    request: Request,
    user_id: uuid.UUID,
    payload: AdminResetPasswordRequest,
    current_admin: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> AdminUserSummaryOut:
    """
    Fulfills a forgot-password escalation from a subordinate by issuing a temporary
    password, clearing reset_requested, and revoking existing sessions.
    """
    stmt = select(User).options(selectinload(User.upline_manager)).where(User.id == user_id)
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user or user.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    verify_plant_access(current_admin, user.plant_location)

    user.hashed_password = get_password_hash(payload.temporary_password)
    user.reset_requested = False
    user.reset_requested_at = None
    user.must_change_password = payload.force_change_on_login

    revoked_count = await _revoke_all_user_sessions(db, user.id)

    await _record_audit_log(
        db=db,
        actor_id=current_admin.id,
        target_user_id=user.id,
        action="ADMIN_PASSWORD_RESET",
        details={
            "force_change_on_login": payload.force_change_on_login,
            "revoked_sessions": revoked_count,
        },
        ip_address=_extract_client_ip(request),
    )
    await db.commit()
    return _serialize_user_summary(user)


# ---------------------------------------------------------------------------
# Roles & Granular Permissions Management
# ---------------------------------------------------------------------------


@router.get("/permissions", response_model=list[PermissionOut])
async def list_permissions(
    _: User = Depends(require_permission("roles:manage")),
    db: AsyncSession = Depends(get_db),
) -> list[PermissionOut]:
    """Lists all granular capability codes available for role mapping."""
    stmt = select(Permission).order_by(Permission.module.asc(), Permission.code.asc())
    perms = (await db.execute(stmt)).scalars().all()
    return [PermissionOut.model_validate(p) for p in perms]


@router.get("/roles", response_model=list[RoleOut])
async def list_roles(
    _: User = Depends(require_permission("users:read")),
    db: AsyncSession = Depends(get_db),
) -> list[RoleOut]:
    """Lists all system and custom roles along with their mapped permissions."""
    stmt = select(Role).order_by(Role.is_system_role.desc(), Role.name.asc())
    roles = (await db.execute(stmt)).scalars().all()
    return [RoleOut.model_validate(r) for r in roles]


@router.post("/roles", response_model=RoleOut, status_code=status.HTTP_201_CREATED)
async def create_custom_role(
    payload: CreateRoleRequest,
    _: User = Depends(require_permission("roles:manage")),
    db: AsyncSession = Depends(get_db),
) -> RoleOut:
    """Creates a custom RBAC role mapped to a set of granular permission codes."""
    normalized_name = payload.name.strip().upper().replace(" ", "_")

    existing = (
        await db.execute(select(Role).where(Role.name == normalized_name))
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Role '{normalized_name}' already exists.",
        )

    requested_codes = {code.strip().lower() for code in payload.permission_codes}
    perm_stmt = select(Permission).where(Permission.code.in_(requested_codes))
    matched_perms = list((await db.execute(perm_stmt)).scalars().all())

    found_codes = {p.code for p in matched_perms}
    missing_codes = requested_codes - found_codes
    if missing_codes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown permission code(s): {sorted(missing_codes)}",
        )

    new_role = Role(
        name=normalized_name,
        description=payload.description,
        is_system_role=False,
        permissions=matched_perms,
    )
    db.add(new_role)
    await db.commit()
    await db.refresh(new_role)
    return RoleOut.model_validate(new_role)


# ---------------------------------------------------------------------------
# Cross-Functional Team (CFT) Management
# ---------------------------------------------------------------------------


@router.get("/teams", response_model=list[TeamOut])
async def list_teams(
    current_admin: User = Depends(require_permission("users:read")),
    db: AsyncSession = Depends(get_db),
) -> list[TeamOut]:
    """Lists Cross-Functional Teams (CFTs) visible to the admin's plant scope."""
    stmt = select(Team).options(selectinload(Team.members)).where(Team.is_active.is_(True))
    if current_admin.role.name != "SUPER_ADMIN" and current_admin.plant_location != "ALL":
        stmt = stmt.where(Team.plant_location == current_admin.plant_location)

    teams = (await db.execute(stmt.order_by(Team.name.asc()))).scalars().all()
    return [
        TeamOut(
            id=t.id,
            name=t.name,
            plant_location=t.plant_location,
            lead_user_id=t.lead_user_id,
            description=t.description,
            is_active=t.is_active,
            member_count=len(t.members),
            created_at=t.created_at,
        )
        for t in teams
    ]


@router.post("/teams", response_model=TeamOut, status_code=status.HTTP_201_CREATED)
async def create_team(
    payload: TeamCreateRequest,
    current_admin: User = Depends(require_permission("teams:manage")),
    db: AsyncSession = Depends(get_db),
) -> TeamOut:
    """Creates a Cross-Functional Team (CFT) for an Uno Minda plant."""
    normalized_plant = payload.plant_location.strip().upper()
    verify_plant_access(current_admin, normalized_plant)

    dup = (
        await db.execute(select(Team).where(func.lower(Team.name) == payload.name.strip().lower()))
    ).scalar_one_or_none()
    if dup:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A team with this name already exists.",
        )

    team = Team(
        name=payload.name.strip(),
        plant_location=normalized_plant,
        lead_user_id=payload.lead_user_id,
        description=payload.description,
    )
    db.add(team)
    await db.commit()
    await db.refresh(team)

    return TeamOut(
        id=team.id,
        name=team.name,
        plant_location=team.plant_location,
        lead_user_id=team.lead_user_id,
        description=team.description,
        is_active=team.is_active,
        member_count=0,
        created_at=team.created_at,
    )


@router.post("/teams/{team_id}/members", status_code=status.HTTP_200_OK)
async def assign_team_member(
    team_id: uuid.UUID,
    payload: TeamMemberAssignRequest,
    current_admin: User = Depends(require_permission("teams:manage")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Assigns or updates an employee's functional discipline inside a CFT."""
    team = (await db.execute(select(Team).where(Team.id == team_id))).scalar_one_or_none()
    if not team or not team.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found.")

    verify_plant_access(current_admin, team.plant_location)

    user = (await db.execute(select(User).where(User.id == payload.user_id))).scalar_one_or_none()
    if not user or user.is_deleted or not user.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active user not found.")

    existing = (
        await db.execute(
            select(TeamMember).where(
                TeamMember.team_id == team_id,
                TeamMember.user_id == payload.user_id,
            )
        )
    ).scalar_one_or_none()

    normalized_discipline = payload.discipline.strip().upper()
    if existing:
        existing.discipline = normalized_discipline
    else:
        db.add(
            TeamMember(
                team_id=team_id,
                user_id=payload.user_id,
                discipline=normalized_discipline,
            )
        )

    await db.commit()
    return {
        "message": "Team membership updated.",
        "team_id": str(team_id),
        "user_id": str(payload.user_id),
        "discipline": normalized_discipline,
    }

@router.post("/maintenance/run-overdue-sweep")
async def trigger_manual_overdue_sweep(
    dispatch_emails: bool = Query(
        default=True,
        description="Set true to dispatch Resend escalation emails to owners & upline managers",
    ),
    current_admin: User = Depends(require_permission("users:manage")),
) -> dict:
    """
    Executes the nightly APQP overdue sweep immediately on demand:
      - Marks past-due OPEN observations as OVERDUE
      - Marks past-due DMP activities as DELAYED
      - Recalculates Project Rating %, Grade (A-D), and Master Matrix RAG caches
    """
    if current_admin.role.name not in ("SUPER_ADMIN", "ADMIN_1"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only SUPER_ADMIN or ADMIN_1 can trigger system maintenance sweeps.",
        )
    result = await execute_overdue_sweep(dispatch_emails=dispatch_emails)
    return {
        "message": "Overdue SLA sweep executed successfully.",
        "triggered_by": current_admin.employee_id,
        "summary": result,
    }