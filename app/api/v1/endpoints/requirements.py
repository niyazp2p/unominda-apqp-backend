import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import Project
from app.models.identity import User
from app.models.requirements import ProjectRequirement, RequirementAuditLog
from app.schemas.requirements import (
    PaginatedRequirementsResponse,
    RequirementArchiveRequest,
    RequirementAuditLogOut,
    RequirementConvertRequest,
    RequirementCreateRequest,
    RequirementOut,
    RequirementReviewRequest,
    RequirementsOverviewResponse,
    RequirementUpdateRequest,
)
from app.services.requirements_service import RequirementsService

router = APIRouter(
    tags=["Requirements Management"],
    dependencies=[Depends(api_rate_limiter)],
)


async def _get_project_with_plant_check(
    db: AsyncSession, project_id: uuid.UUID, user: User
) -> Project:
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        )
    verify_plant_access(user, project.plant_location)
    return project


async def _get_requirement_with_plant_check(
    db: AsyncSession, req_id: uuid.UUID, user: User
) -> ProjectRequirement:
    stmt = (
        select(ProjectRequirement)
        .options(
            selectinload(ProjectRequirement.project),
            selectinload(ProjectRequirement.requested_by),
            selectinload(ProjectRequirement.assigned_reviewer),
            selectinload(ProjectRequirement.reviewed_by),
        )
        .where(ProjectRequirement.id == req_id)
    )
    req = (await db.execute(stmt)).scalar_one_or_none()
    if not req:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Requirement not found."
        )
    verify_plant_access(user, req.project.plant_location)
    return req


@router.get(
    "/projects/{project_id}/requirements/overview",
    response_model=RequirementsOverviewResponse,
)
async def get_requirements_overview(
    project_id: uuid.UUID,
    days: int = Query(default=30, ge=7, le=365),
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> RequirementsOverviewResponse:
    """
    Powers the Requirements Management Overview sub-tab:
    5 KPI cards with 30-day % deltas, Requirements Trend area chart,
    Status Donut breakdown, and Recent Requirements table.
    """
    project = await _get_project_with_plant_check(db, project_id, current_user)
    return await RequirementsService.get_overview(db, project, trend_days=days)


@router.get(
    "/projects/{project_id}/requirements",
    response_model=PaginatedRequirementsResponse,
)
async def list_project_requirements(
    project_id: uuid.UUID,
    status_filter: Optional[str] = Query(
        default=None,
        alias="status",
        description="Comma-separated statuses (e.g. PENDING_REVIEW,IN_REVIEW or APPROVED, REJECTED, ARCHIVED)",
    ),
    priority: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> PaginatedRequirementsResponse:
    """Powers All Requirements, Pending Review, Approved, Rejected, and Archived sub-tabs."""
    await _get_project_with_plant_check(db, project_id, current_user)
    return await RequirementsService.list_requirements(
        db=db,
        project_id=project_id,
        status_filter=status_filter,
        priority=priority,
        category=category,
        search=search,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/projects/{project_id}/requirements",
    response_model=RequirementOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_project_requirement(
    project_id: uuid.UUID,
    payload: RequirementCreateRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> RequirementOut:
    """Creates a new requirement inside the project (+ New Requirement button)."""
    project = await _get_project_with_plant_check(db, project_id, current_user)
    req = await RequirementsService.create_requirement(
        db=db, project=project, payload=payload, actor=current_user
    )
    return RequirementOut.model_validate(req)


@router.get("/requirements/{req_id}", response_model=RequirementOut)
async def get_requirement_detail(
    req_id: uuid.UUID,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> RequirementOut:
    """Fetches full requirement details for the nested Eye-Icon Detail Drawer."""
    req = await _get_requirement_with_plant_check(db, req_id, current_user)
    return RequirementOut.model_validate(req)


@router.patch("/requirements/{req_id}", response_model=RequirementOut)
async def update_requirement_detail(
    req_id: uuid.UUID,
    payload: RequirementUpdateRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> RequirementOut:
    """Updates requirement specification, priority, or submits a DRAFT for review."""
    req = await _get_requirement_with_plant_check(db, req_id, current_user)
    updated = await RequirementsService.update_requirement(
        db=db, req=req, payload=payload, actor=current_user
    )
    return RequirementOut.model_validate(updated)


@router.post("/requirements/{req_id}/review", response_model=RequirementOut)
async def review_requirement(
    req_id: uuid.UUID,
    payload: RequirementReviewRequest,
    current_user: User = Depends(require_permission("checklist:review")),
    db: AsyncSession = Depends(get_db),
) -> RequirementOut:
    """Moves requirement to IN_REVIEW, APPROVED, or REJECTED."""
    req = await _get_requirement_with_plant_check(db, req_id, current_user)
    reviewed = await RequirementsService.review_requirement(
        db=db, req=req, payload=payload, actor=current_user
    )
    return RequirementOut.model_validate(reviewed)


@router.post("/requirements/{req_id}/convert", response_model=RequirementOut)
async def convert_requirement_to_dmp(
    req_id: uuid.UUID,
    payload: RequirementConvertRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> RequirementOut:
    """Marks an APPROVED requirement as Converted and optionally creates a tracked Gate DMP task."""
    req = await _get_requirement_with_plant_check(db, req_id, current_user)
    converted = await RequirementsService.convert_requirement(
        db=db, req=req, payload=payload, actor=current_user
    )
    return RequirementOut.model_validate(converted)


@router.post("/requirements/{req_id}/archive", response_model=RequirementOut)
async def archive_or_restore_requirement(
    req_id: uuid.UUID,
    payload: RequirementArchiveRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> RequirementOut:
    """Archives or restores a requirement."""
    req = await _get_requirement_with_plant_check(db, req_id, current_user)
    prev_status = req.status
    req.status = "ARCHIVED" if payload.archive else "DRAFT"

    db.add(
        RequirementAuditLog(
            requirement_id=req.id,
            action="ARCHIVED" if payload.archive else "RESTORED",
            from_status=prev_status,
            to_status=req.status,
            actor_id=current_user.id,
            remarks=payload.remarks,
        )
    )
    await db.commit()
    refreshed = await _get_requirement_with_plant_check(db, req_id, current_user)
    return RequirementOut.model_validate(refreshed)


@router.get(
    "/requirements/{req_id}/history",
    response_model=List[RequirementAuditLogOut],
)
async def get_requirement_history(
    req_id: uuid.UUID,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> List[RequirementAuditLogOut]:
    """Returns the chronological audit log for the nested History Drawer."""
    await _get_requirement_with_plant_check(db, req_id, current_user)
    stmt = (
        select(RequirementAuditLog)
        .options(selectinload(RequirementAuditLog.actor))
        .where(RequirementAuditLog.requirement_id == req_id)
        .order_by(RequirementAuditLog.created_at.desc())
    )
    logs = (await db.execute(stmt)).scalars().all()
    return [RequirementAuditLogOut.model_validate(entry) for entry in logs]