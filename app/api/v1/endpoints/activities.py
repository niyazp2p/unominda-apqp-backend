import math
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import DMPActivity, Project, ProjectGate
from app.models.identity import User
from app.schemas.apqp import (
    GlobalActivitiesKPIsOut,
    PaginatedActivitiesResponse,
)
from app.services.dmp_service import DMPService

router = APIRouter(
    prefix="/activities",
    tags=["Global Activities & Tasks"],
    dependencies=[Depends(api_rate_limiter)],
)


@router.get("", response_model=PaginatedActivitiesResponse)
async def list_global_activities(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    tab: str = Query(
        default="all",
        description="all | assigned | mine | pending | overdue | blockers",
    ),
    project_id: Optional[uuid.UUID] = Query(default=None),
    gate_number: Optional[int] = Query(default=None, ge=1, le=4),
    department: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    search: Optional[str] = Query(default=None),
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> PaginatedActivitiesResponse:
    """
    Powers Concept 2 (Activities & Tasks Hub) with global plant-scoped KPI cards
    and tab/department/gate filtering across all APQP programs.
    """
    today = datetime.now(timezone.utc).date()

    # Base plant scope filter
    plant_filters = [DMPActivity.is_applicable.is_(True), DMPActivity.status != "NA"]
    if current_user.role.name != "SUPER_ADMIN" and current_user.plant_location != "ALL":
        plant_filters.append(Project.plant_location == current_user.plant_location)
    if project_id:
        plant_filters.append(DMPActivity.project_id == project_id)

    # 1. Compute Global KPI Cards across scoped activities
    kpi_stmt = (
        select(DMPActivity)
        .join(Project, DMPActivity.project_id == Project.id)
        .where(*plant_filters)
    )
    all_scoped = (await db.execute(kpi_stmt)).scalars().all()
    total_act = len(all_scoped)
    comp_cnt = sum(1 for a in all_scoped if a.status in ("COMPLETED", "CLOSED_WITH_DELAY"))
    in_prog_cnt = sum(1 for a in all_scoped if a.status == "IN_PROGRESS")
    pend_cnt = sum(1 for a in all_scoped if a.status == "NOT_STARTED")
    overdue_cnt = sum(
        1
        for a in all_scoped
        if a.status == "DELAYED"
        or (
            a.status not in ("COMPLETED", "CLOSED_WITH_DELAY", "NA")
            and a.plan_end_date is not None
            and a.plan_end_date < today
        )
    )
    blocker_cnt = sum(1 for a in all_scoped if a.is_blocker)

    def _pct(val: int) -> float:
        return round((val / total_act) * 100.0, 1) if total_act else 0.0

    kpis = GlobalActivitiesKPIsOut(
        total_activities=total_act,
        completed_count=comp_cnt,
        completed_pct=_pct(comp_cnt),
        in_progress_count=in_prog_cnt,
        in_progress_pct=_pct(in_prog_cnt),
        pending_count=pend_cnt,
        pending_pct=_pct(pend_cnt),
        overdue_count=overdue_cnt,
        overdue_pct=_pct(overdue_cnt),
        blockers_count=blocker_cnt,
        blockers_pct=_pct(blocker_cnt),
    )

    # 2. Apply Tab & Dropdown Filters for Paginated Grid
    grid_filters = list(plant_filters)
    normalized_tab = tab.strip().lower()
    if normalized_tab == "mine":
        grid_filters.append(
            or_(
                DMPActivity.owner_user_id == current_user.id,
                Project.responsible_dsn_id == current_user.id,
            )
        )
    elif normalized_tab == "assigned":
        grid_filters.append(DMPActivity.owner_user_id.is_not(None))
    elif normalized_tab == "pending":
        grid_filters.append(DMPActivity.status == "NOT_STARTED")
    elif normalized_tab == "overdue":
        grid_filters.append(
            or_(
                DMPActivity.status == "DELAYED",
                (
                    DMPActivity.status.notin_(("COMPLETED", "CLOSED_WITH_DELAY", "NA"))
                    & (DMPActivity.plan_end_date < today)
                ),
            )
        )
    elif normalized_tab == "blockers":
        grid_filters.append(DMPActivity.is_blocker.is_(True))

    if gate_number:
        grid_filters.append(ProjectGate.gate_number == gate_number)
    if department and department.strip().upper() != "ALL":
        grid_filters.append(func.upper(DMPActivity.department) == department.strip().upper())
    if status_filter and status_filter.strip().upper() != "ALL":
        grid_filters.append(func.upper(DMPActivity.status) == status_filter.strip().upper())
    if search and search.strip():
        pat = f"%{search.strip()}%"
        grid_filters.append(
            or_(
                DMPActivity.activity_name.ilike(pat),
                DMPActivity.apqp_sno.ilike(pat),
                Project.project_code.ilike(pat),
            )
        )

    total_filtered = (
        await db.execute(
            select(func.count(DMPActivity.id))
            .join(Project, DMPActivity.project_id == Project.id)
            .join(ProjectGate, DMPActivity.gate_id == ProjectGate.id)
            .where(*grid_filters)
        )
    ).scalar_one()

    offset = (page - 1) * page_size
    rows_stmt = (
        select(DMPActivity, Project, ProjectGate.gate_number)
        .join(Project, DMPActivity.project_id == Project.id)
        .join(ProjectGate, DMPActivity.gate_id == ProjectGate.id)
        .options(
            selectinload(DMPActivity.owner),
            selectinload(DMPActivity.checker),
            selectinload(DMPActivity.approver),
            selectinload(DMPActivity.depends_on),
            selectinload(DMPActivity.linked_checklists),
        )
        .where(*grid_filters)
        .order_by(Project.project_code.asc(), ProjectGate.gate_number.asc(), DMPActivity.serial_no.asc())
        .offset(offset)
        .limit(page_size)
    )
    results = (await db.execute(rows_stmt)).all()

    items = [
        DMPService.serialize_activity(act, g_num, proj)
        for act, proj, g_num in results
    ]

    return PaginatedActivitiesResponse(
        kpis=kpis,
        items=items,
        total=total_filtered,
        page=page,
        page_size=page_size,
        total_pages=max(1, math.ceil(total_filtered / page_size)),
    )