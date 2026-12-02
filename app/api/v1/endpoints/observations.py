import math
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import (
    ChecklistResponse,
    Observation,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.models.identity import User
from app.schemas.checklists import (
    ObservationCreateRequest,
    ObservationOut,
    ObservationSubmitFixRequest,
    ObservationVerifyCloseRequest,
    PaginatedObservationsResponse,
)
from app.services.checklist_service import ChecklistService
from app.services.email_service import EmailService

router = APIRouter(
    prefix="/observations",
    tags=["Observations & Action Tickets"],
    dependencies=[Depends(api_rate_limiter)],
)


async def _load_observation_full(
    db: AsyncSession, obs_id: uuid.UUID
) -> tuple[Observation, int]:
    stmt = (
        select(Observation)
        .options(
            selectinload(Observation.project),
            selectinload(Observation.checklist).selectinload(ProjectChecklist.gate),
            selectinload(Observation.response).selectinload(
                ChecklistResponse.observations
            ),
            selectinload(Observation.assigned_to),
            selectinload(Observation.raised_by),
            selectinload(Observation.verified_by),
        )
        .where(Observation.id == obs_id)
    )
    obs = (await db.execute(stmt)).scalar_one_or_none()
    if not obs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Observation ticket not found.",
        )
    return obs, obs.checklist.gate.gate_number


@router.get("", response_model=PaginatedObservationsResponse)
async def list_observations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    project_id: Optional[uuid.UUID] = Query(default=None),
    gate_number: Optional[int] = Query(default=None, ge=1, le=4),
    status_filter: Optional[str] = Query(
        default=None,
        alias="status",
        description="Filter by OPEN, OVERDUE, or CLOSED",
    ),
    assigned_to_id: Optional[uuid.UUID] = Query(default=None),
    overdue_only: bool = Query(default=False),
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> PaginatedObservationsResponse:
    """Lists checksheet observation tickets scoped to the user's plant permissions."""
    today = datetime.now(timezone.utc).date()

    base_stmt = (
        select(Observation)
        .join(Project, Observation.project_id == Project.id)
        .join(ProjectGate, Observation.gate_id == ProjectGate.id)
    )
    count_stmt = (
        select(func.count(Observation.id))
        .join(Project, Observation.project_id == Project.id)
        .join(ProjectGate, Observation.gate_id == ProjectGate.id)
    )

    filters = []
    if current_user.role.name != "SUPER_ADMIN" and current_user.plant_location != "ALL":
        filters.append(Project.plant_location == current_user.plant_location)

    if project_id:
        filters.append(Observation.project_id == project_id)
    if gate_number:
        filters.append(ProjectGate.gate_number == gate_number)
    if assigned_to_id:
        filters.append(Observation.assigned_to_id == assigned_to_id)

    if overdue_only:
        filters.append(
            or_(
                Observation.status == "OVERDUE",
                (Observation.status == "OPEN") & (Observation.target_date < today),
            )
        )
    elif status_filter:
        normalized_status = status_filter.strip().upper()
        if normalized_status == "OVERDUE":
            filters.append(
                or_(
                    Observation.status == "OVERDUE",
                    (Observation.status == "OPEN") & (Observation.target_date < today),
                )
            )
        elif normalized_status == "OPEN":
            filters.append(
                (Observation.status == "OPEN") & (Observation.target_date >= today)
            )
        else:
            filters.append(Observation.status == normalized_status)

    total = (await db.execute(count_stmt.where(*filters))).scalar_one()

    offset = (page - 1) * page_size
    data_stmt = (
        base_stmt.options(
            selectinload(Observation.project),
            selectinload(Observation.checklist).selectinload(ProjectChecklist.gate),
            selectinload(Observation.response),
            selectinload(Observation.assigned_to),
            selectinload(Observation.raised_by),
            selectinload(Observation.verified_by),
        )
        .where(*filters)
        .order_by(Observation.target_date.asc(), Observation.created_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    rows = (await db.execute(data_stmt)).scalars().all()

    items = [
        ChecklistService.serialize_observation(
            obs=row,
            project=row.project,
            gate_number=row.checklist.gate.gate_number,
            checklist=row.checklist,
            response=row.response,
        )
        for row in rows
    ]

    return PaginatedObservationsResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=max(1, math.ceil(total / page_size)),
    )


@router.post(
    "",
    response_model=ObservationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_observation_ticket(
    payload: ObservationCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permission("checklist:review")),
    db: AsyncSession = Depends(get_db),
) -> ObservationOut:
    """
    Logs a new non-conformance / action ticket against a checksheet question,
    flags the parent question OPEN/OVERDUE, and notifies the assignee via Resend.
    """
    resp_stmt = (
        select(ChecklistResponse)
        .options(
            selectinload(ChecklistResponse.checklist).selectinload(
                ProjectChecklist.project
            ),
            selectinload(ChecklistResponse.checklist).selectinload(
                ProjectChecklist.gate
            ),
        )
        .where(ChecklistResponse.id == payload.response_id)
    )
    resp = (await db.execute(resp_stmt)).scalar_one_or_none()
    if not resp:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Parent checksheet question not found.",
        )

    checklist = resp.checklist
    gate = checklist.gate
    project = checklist.project
    verify_plant_access(current_user, project.plant_location)

    if gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Gate {gate.gate_number} is already approved and locked.",
        )

    assignee = (
        await db.execute(select(User).where(User.id == payload.assigned_to_id))
    ).scalar_one_or_none()
    if not assignee or assignee.is_deleted or not assignee.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Assigned user not found or inactive.",
        )

    today = datetime.now(timezone.utc).date()
    ticket_no = await ChecklistService.generate_ticket_number(db)
    obs_status = "OVERDUE" if payload.target_date < today else "OPEN"

    new_obs = Observation(
        ticket_number=ticket_no,
        project_id=project.id,
        gate_id=gate.id,
        checklist_id=checklist.id,
        response_id=resp.id,
        issue_description=payload.issue_description.strip(),
        action_plan=payload.action_plan.strip() if payload.action_plan else None,
        assigned_to_id=assignee.id,
        raised_by_id=current_user.id,
        target_date=payload.target_date,
        status=obs_status,
    )
    db.add(new_obs)

    # Synchronize parent question status
    resp.status = obs_status
    resp.reviewed_by_id = current_user.id
    if not checklist.review_date:
        checklist.review_date = today

    await db.flush()
    await ChecklistService.recalculate_project_health(db, project.id)
    await db.commit()

    background_tasks.add_task(
        EmailService.send_observation_assigned_alert,
        assignee_email=assignee.email,
        assignee_name=assignee.full_name,
        ticket_number=new_obs.ticket_number,
        project_code=project.project_code,
        customer_name=project.customer_name,
        model_name=project.model_name,
        plant_location=project.plant_location,
        sop_code=checklist.sop_code,
        item_code=resp.item_code,
        issue_description=new_obs.issue_description,
        target_date=new_obs.target_date.isoformat(),
        raised_by_name=current_user.full_name,
    )

    loaded_obs, g_num = await _load_observation_full(db, new_obs.id)
    return ChecklistService.serialize_observation(
        obs=loaded_obs,
        project=loaded_obs.project,
        gate_number=g_num,
        checklist=loaded_obs.checklist,
        response=loaded_obs.response,
    )


@router.patch("/{obs_id}/submit-fix", response_model=ObservationOut)
async def submit_observation_fix(
    obs_id: uuid.UUID,
    payload: ObservationSubmitFixRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> ObservationOut:
    """
    Allows the Design Engineer / CFT owner to submit a corrective action plan
    and verification evidence URL for NPC review.
    """
    obs, gate_number = await _load_observation_full(db, obs_id)
    verify_plant_access(current_user, obs.project.plant_location)

    if obs.status == "CLOSED":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Observation {obs.ticket_number} is already closed.",
        )

    obs.action_plan = payload.action_plan.strip()
    if payload.closure_remarks is not None:
        obs.closure_remarks = payload.closure_remarks.strip() or None
    if payload.evidence_url is not None:
        obs.evidence_url = payload.evidence_url.strip() or None

    await db.commit()

    refreshed, _ = await _load_observation_full(db, obs.id)
    return ChecklistService.serialize_observation(
        obs=refreshed,
        project=refreshed.project,
        gate_number=gate_number,
        checklist=refreshed.checklist,
        response=refreshed.response,
    )


@router.patch("/{obs_id}/verify-close", response_model=ObservationOut)
async def verify_and_close_observation(
    obs_id: uuid.UUID,
    payload: ObservationVerifyCloseRequest,
    current_user: User = Depends(require_permission("checklist:review")),
    db: AsyncSession = Depends(get_db),
) -> ObservationOut:
    """
    NPC Reviewer verifies submitted evidence, closes the Observation ticket,
    auto-closes the parent checksheet question if all sibling tickets are closed,
    and recalculates the project's Rating % and Grade.
    """
    obs, gate_number = await _load_observation_full(db, obs_id)
    verify_plant_access(current_user, obs.project.plant_location)

    if obs.checklist.gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Gate {gate_number} is already approved and locked.",
        )

    now = datetime.now(timezone.utc)
    obs.status = "CLOSED"
    obs.closed_at = now
    obs.verified_by_id = current_user.id
    if payload.closure_remarks is not None:
        obs.closure_remarks = payload.closure_remarks.strip() or None

    parent_resp = obs.response
    if payload.mom_notes is not None:
        parent_resp.mom_notes = payload.mom_notes.strip() or None

    # Auto-close parent checksheet question if no other OPEN/OVERDUE tickets remain on it
    remaining_open = [
        sibling
        for sibling in (parent_resp.observations or [])
        if sibling.id != obs.id and sibling.status in ("OPEN", "OVERDUE")
    ]
    if not remaining_open:
        parent_resp.status = "CLOSED"
        parent_resp.reviewed_by_id = current_user.id

    await db.flush()
    await ChecklistService.recalculate_project_health(db, obs.project_id)
    await db.commit()

    refreshed, _ = await _load_observation_full(db, obs.id)
    return ChecklistService.serialize_observation(
        obs=refreshed,
        project=refreshed.project,
        gate_number=gate_number,
        checklist=refreshed.checklist,
        response=refreshed.response,
    )