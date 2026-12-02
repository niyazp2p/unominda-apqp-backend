import math
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.apqp_templates import populate_project_defaults
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import DMPRevision, Project, ProjectGate
from app.models.identity import Team, User
from app.schemas.apqp import (
    PaginatedProjectsResponse,
    ProjectCreateRequest,
    ProjectDetailResponse,
    ProjectGateSummaryOut,
    ProjectSummaryOut,
    ProjectUpdateRequest,
    UserRefOut,
)
from app.services.dmp_service import DMPService

router = APIRouter(
    prefix="/projects",
    tags=["APQP Projects"],
    dependencies=[Depends(api_rate_limiter)],
)

GATE_NUMBER_NAMES = {
    1: "Requirement Review",
    2: "Design Review",
    3: "Validation Review",
    4: "Release Approval",
}


async def _generate_project_code(db: AsyncSession) -> str:
    year = datetime.now(timezone.utc).year
    prefix = f"PRJ-{year}-"
    count_stmt = select(func.count(Project.id)).where(
        Project.project_code.like(f"{prefix}%")
    )
    seq = (await db.execute(count_stmt)).scalar_one() + 1
    candidate = f"{prefix}{seq:04d}"

    while (
        await db.execute(select(Project.id).where(Project.project_code == candidate))
    ).scalar_one_or_none():
        seq += 1
        candidate = f"{prefix}{seq:04d}"
    return candidate


def _serialize_project_summary(project: Project) -> ProjectSummaryOut:
    return ProjectSummaryOut(
        id=project.id,
        project_code=project.project_code,
        development_type=project.development_type,
        customer_name=project.customer_name,
        model_name=project.model_name,
        customer_part_numbers=project.customer_part_numbers or [],
        customer_product_names=project.customer_product_names or [],
        minda_product_names=project.minda_product_names or [],
        umkl_code=project.umkl_code,
        plant_location=project.plant_location,
        category=project.category,
        mds_release_status=project.mds_release_status,
        mds_release_date=project.mds_release_date,
        microplan_release_date=project.microplan_release_date,
        responsible_dsn=UserRefOut.model_validate(project.responsible_dsn),
        team_id=project.team_id,
        team_name=project.team.name if project.team else None,
        dmp_plan_status=project.dmp_plan_status,
        dmp_plan_submitted_by=UserRefOut.model_validate(project.dmp_plan_submitted_by)
        if project.dmp_plan_submitted_by
        else None,
        dmp_plan_submitted_at=project.dmp_plan_submitted_at,
        dmp_plan_approved_by=UserRefOut.model_validate(project.dmp_plan_approved_by)
        if project.dmp_plan_approved_by
        else None,
        dmp_plan_approved_at=project.dmp_plan_approved_at,
        dmp_plan_approval_remarks=project.dmp_plan_approval_remarks,
        current_gate_number=project.current_gate_number,
        current_gate_name=GATE_NUMBER_NAMES.get(
            project.current_gate_number, f"Gate {project.current_gate_number}"
        ),
        overall_status=project.overall_status,
        project_rating=project.project_rating,
        project_grade=project.project_grade,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


async def _load_project_detail(
    db: AsyncSession, project_id: uuid.UUID
) -> ProjectDetailResponse:
    stmt = (
        select(Project)
        .options(
            selectinload(Project.responsible_dsn),
            selectinload(Project.dmp_plan_submitted_by),
            selectinload(Project.dmp_plan_approved_by),
            selectinload(Project.team),
            selectinload(Project.gates).selectinload(ProjectGate.submitted_by),
            selectinload(Project.gates).selectinload(ProjectGate.admin1_approved_by),
            selectinload(Project.gates).selectinload(ProjectGate.admin2_approved_by),
            selectinload(Project.milestones),
            selectinload(Project.dmp_revisions).selectinload(DMPRevision.prepared_by),
            selectinload(Project.dmp_revisions).selectinload(DMPRevision.verified_by),
            selectinload(Project.dmp_revisions).selectinload(DMPRevision.approved_by),
        )
        .where(Project.id == project_id)
    )
    project = (await db.execute(stmt)).scalar_one_or_none()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        )

    gates_out = [
        ProjectGateSummaryOut(
            id=g.id,
            gate_number=g.gate_number,
            gate_code=g.gate_code,
            gate_name=g.gate_name,
            status=g.status,
            rag_indicator=g.rag_indicator,
            submitted_by=UserRefOut.model_validate(g.submitted_by)
            if g.submitted_by
            else None,
            submitted_for_approval_at=g.submitted_for_approval_at,
            admin1_approved_by=UserRefOut.model_validate(g.admin1_approved_by)
            if g.admin1_approved_by
            else None,
            admin1_approved_at=g.admin1_approved_at,
            admin2_approved_by=UserRefOut.model_validate(g.admin2_approved_by)
            if g.admin2_approved_by
            else None,
            admin2_approved_at=g.admin2_approved_at,
            unlocked_at=g.unlocked_at,
            completed_at=g.completed_at,
        )
        for g in sorted(project.gates, key=lambda x: x.gate_number)
    ]

    milestones_out = [
        DMPService.serialize_milestone(m) for m in project.milestones
    ]
    latest_rev = (
        DMPService.serialize_revision(project.dmp_revisions[0])
        if project.dmp_revisions
        else None
    )

    summary = _serialize_project_summary(project)
    return ProjectDetailResponse(
        **summary.model_dump(),
        gates=gates_out,
        milestones=milestones_out,
        latest_revision=latest_rev,
    )


@router.post(
    "",
    response_model=ProjectDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(
    payload: ProjectCreateRequest,
    current_user: User = Depends(require_permission("project:create")),
    db: AsyncSession = Depends(get_db),
) -> ProjectDetailResponse:
    """
    Req #3: Restricted to ADMIN_1 and SUPER_ADMIN.
    Creates a new APQP project in DRAFT_PLAN state and auto-populates:
      - 4 Stage-Gates (Gate 1 IN_PROGRESS, Gates 2-4 LOCKED)
      - Standard Gate 1-4 DMP activities
      - Customer OTS & Minda milestone tracks
      - Instantiated SOP Quality Checksheets
      - Initial DMP Revision '01'
    """
    if current_user.role.name not in ("SUPER_ADMIN", "ADMIN_1"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admin or Super Admin can create projects and initialize DMP plans.",
        )

    normalized_plant = payload.plant_location.strip().upper()
    verify_plant_access(current_user, normalized_plant)

    dsn_user = (
        await db.execute(select(User).where(User.id == payload.responsible_dsn_id))
    ).scalar_one_or_none()
    if not dsn_user or dsn_user.is_deleted or not dsn_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Responsible Design Engineer not found or inactive.",
        )

    if payload.team_id:
        team = (
            await db.execute(select(Team).where(Team.id == payload.team_id))
        ).scalar_one_or_none()
        if not team or not team.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Assigned CFT team not found.",
            )

    if payload.project_code and payload.project_code.strip():
        project_code = payload.project_code.strip().upper()
        dup = (
            await db.execute(
                select(Project.id).where(Project.project_code == project_code)
            )
        ).scalar_one_or_none()
        if dup:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Project code '{project_code}' already exists.",
            )
    else:
        project_code = await _generate_project_code(db)

    project = Project(
        project_code=project_code,
        development_type=payload.development_type,
        customer_name=payload.customer_name.strip().upper(),
        model_name=payload.model_name.strip().upper(),
        customer_part_numbers=[p.strip() for p in payload.customer_part_numbers if p.strip()],
        customer_product_names=[p.strip() for p in payload.customer_product_names if p.strip()],
        minda_product_names=[p.strip() for p in payload.minda_product_names if p.strip()],
        umkl_code=payload.umkl_code.strip() if payload.umkl_code else None,
        plant_location=normalized_plant,
        category=payload.category,
        mds_release_status=payload.mds_release_status,
        mds_release_date=payload.mds_release_date,
        microplan_release_date=payload.microplan_release_date,
        responsible_dsn_id=dsn_user.id,
        team_id=payload.team_id,
        created_by_id=current_user.id,
        dmp_plan_status="DRAFT_PLAN",
    )
    db.add(project)
    await db.flush()

    await populate_project_defaults(
        db=db,
        project=project,
        created_by_id=current_user.id,
        revision_date=payload.microplan_release_date,
    )
    await db.commit()

    return await _load_project_detail(db, project.id)


@router.get("", response_model=PaginatedProjectsResponse)
async def list_projects(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    search: Optional[str] = Query(
        default=None,
        description="Search by project_code, customer_name, model_name, or umkl_code",
    ),
    plant_location: Optional[str] = Query(default=None),
    customer_name: Optional[str] = Query(default=None),
    development_type: Optional[str] = Query(default=None),
    dmp_plan_status: Optional[str] = Query(default=None),
    current_gate_number: Optional[int] = Query(default=None, ge=1, le=4),
    project_grade: Optional[str] = Query(default=None),
    responsible_dsn_id: Optional[uuid.UUID] = Query(default=None),
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> PaginatedProjectsResponse:
    """Lists APQP programs scoped to the authenticated user's plant permissions."""
    filters = []

    if current_user.role.name != "SUPER_ADMIN" and current_user.plant_location != "ALL":
        filters.append(Project.plant_location == current_user.plant_location)
    elif plant_location:
        filters.append(func.upper(Project.plant_location) == plant_location.strip().upper())

    if customer_name:
        filters.append(func.upper(Project.customer_name) == customer_name.strip().upper())
    if development_type:
        filters.append(func.upper(Project.development_type) == development_type.strip().upper())
    if dmp_plan_status:
        filters.append(func.upper(Project.dmp_plan_status) == dmp_plan_status.strip().upper())
    if current_gate_number:
        filters.append(Project.current_gate_number == current_gate_number)
    if project_grade:
        filters.append(func.upper(Project.project_grade) == project_grade.strip().upper())
    if responsible_dsn_id:
        filters.append(Project.responsible_dsn_id == responsible_dsn_id)

    if search and search.strip():
        pattern = f"%{search.strip()}%"
        filters.append(
            or_(
                Project.project_code.ilike(pattern),
                Project.customer_name.ilike(pattern),
                Project.model_name.ilike(pattern),
                Project.umkl_code.ilike(pattern),
            )
        )

    total = (
        await db.execute(select(func.count(Project.id)).where(*filters))
    ).scalar_one()

    offset = (page - 1) * page_size
    stmt = (
        select(Project)
        .options(
            selectinload(Project.responsible_dsn),
            selectinload(Project.dmp_plan_submitted_by),
            selectinload(Project.dmp_plan_approved_by),
            selectinload(Project.team),
        )
        .where(*filters)
        .order_by(Project.updated_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    projects = (await db.execute(stmt)).scalars().all()

    return PaginatedProjectsResponse(
        items=[_serialize_project_summary(p) for p in projects],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=max(1, math.ceil(total / page_size)),
    )


@router.get("/{project_id}", response_model=ProjectDetailResponse)
async def get_project_detail(
    project_id: uuid.UUID,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> ProjectDetailResponse:
    """Fetches full project header, 4-gate progress, milestones, and latest DMP revision."""
    detail = await _load_project_detail(db, project_id)
    verify_plant_access(current_user, detail.plant_location)
    return detail


@router.patch("/{project_id}", response_model=ProjectDetailResponse)
async def update_project_metadata(
    project_id: uuid.UUID,
    payload: ProjectUpdateRequest,
    current_user: User = Depends(require_permission("project:create")),
    db: AsyncSession = Depends(get_db),
) -> ProjectDetailResponse:
    """Updates project metadata, MDS release status, part numbers, or assigned engineer."""
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        )

    verify_plant_access(current_user, project.plant_location)

    update_data = payload.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        if field in ("customer_name", "model_name") and isinstance(value, str):
            value = value.strip().upper()
        setattr(project, field, value)

    await db.commit()
    return await _load_project_detail(db, project.id)