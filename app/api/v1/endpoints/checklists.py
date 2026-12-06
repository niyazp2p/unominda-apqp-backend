import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import (
    ChecklistResponse,
    ChecklistTemplate,
    ChecklistTemplateItem,
    DMPActivity,
    Observation,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.models.identity import User
from app.schemas.checklists import (
    ChecklistResponseOut,
    ChecklistResponseUpdateRequest,
    ChecklistTemplateCreateRequest,
    ChecklistTemplateOut,
    GlobalChecklistsKPIsOut,
    GlobalChecklistsResponse,
    ProjectChecklistDetailResponse,
    ProjectChecklistHeaderUpdateRequest,
    ProjectChecklistSummaryOut,
)
from app.services.checklist_service import ChecklistService
from app.services.email_service import EmailService

router = APIRouter(
    tags=["Quality Checksheets"],
    dependencies=[Depends(api_rate_limiter)],
)


async def _load_checklist_with_tree(
    db: AsyncSession, checklist_id: uuid.UUID
) -> ProjectChecklist:
    stmt = (
        select(ProjectChecklist)
        .options(
            selectinload(ProjectChecklist.project),
            selectinload(ProjectChecklist.gate),
            selectinload(ProjectChecklist.linked_dmp_activity),
            selectinload(ProjectChecklist.verified_by),
            selectinload(ProjectChecklist.approved_by),
            selectinload(ProjectChecklist.responses).selectinload(
                ChecklistResponse.reviewed_by
            ),
            selectinload(ProjectChecklist.responses)
            .selectinload(ChecklistResponse.observations)
            .selectinload(Observation.assigned_to),
        )
        .where(ProjectChecklist.id == checklist_id)
    )
    checklist = (await db.execute(stmt)).scalar_one_or_none()
    if not checklist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Checksheet not found."
        )
    return checklist


@router.get("/checklist-templates", response_model=list[ChecklistTemplateOut])
async def list_checklist_templates(
    gate_number: Optional[int] = Query(default=None, ge=1, le=4),
    _: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> list[ChecklistTemplateOut]:
    """Lists standardized Uno Minda SOP Checksheet templates."""
    stmt = (
        select(ChecklistTemplate)
        .options(selectinload(ChecklistTemplate.items))
        .where(ChecklistTemplate.is_active.is_(True))
    )
    if gate_number is not None:
        stmt = stmt.where(ChecklistTemplate.gate_number == gate_number)

    templates = (
        await db.execute(
            stmt.order_by(ChecklistTemplate.gate_number.asc(), ChecklistTemplate.sop_code.asc())
        )
    ).scalars().all()
    return [ChecklistTemplateOut.model_validate(t) for t in templates]


@router.get(
    "/projects/{project_id}/checklists",
    response_model=list[ProjectChecklistSummaryOut],
)
async def list_project_checklists(
    project_id: uuid.UUID,
    gate_number: Optional[int] = Query(default=None, ge=1, le=4),
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> list[ProjectChecklistSummaryOut]:
    """Lists all Quality Checksheets for a project with live Open/Closed/Overdue counts and DMP delay flag."""
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        )
    verify_plant_access(current_user, project.plant_location)

    stmt = (
        select(ProjectChecklist)
        .options(
            selectinload(ProjectChecklist.gate),
            selectinload(ProjectChecklist.linked_dmp_activity),
            selectinload(ProjectChecklist.verified_by),
            selectinload(ProjectChecklist.approved_by),
            selectinload(ProjectChecklist.responses).selectinload(
                ChecklistResponse.observations
            ),
        )
        .where(ProjectChecklist.project_id == project.id)
    )
    checklists = (
        await db.execute(stmt.order_by(ProjectChecklist.sop_code.asc()))
    ).scalars().all()

    summaries = []
    for chk in checklists:
        if gate_number is not None and chk.gate.gate_number != gate_number:
            continue
        summaries.append(
            ChecklistService.serialize_checklist_summary(chk, chk.gate.gate_number)
        )

    summaries.sort(key=lambda s: (s.gate_number, s.sop_code))
    return summaries


@router.get("/checklists/{checklist_id}", response_model=ProjectChecklistDetailResponse)
async def get_checklist_detail(
    checklist_id: uuid.UUID,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> ProjectChecklistDetailResponse:
    """Fetches full checksheet header, line-item questions, MOM notes, and observation tickets."""
    checklist = await _load_checklist_with_tree(db, checklist_id)
    verify_plant_access(current_user, checklist.project.plant_location)
    return ChecklistService.serialize_checklist_detail(
        checklist, checklist.gate.gate_number
    )


@router.patch("/checklists/{checklist_id}", response_model=ProjectChecklistDetailResponse)
async def update_checklist_header(
    checklist_id: uuid.UUID,
    payload: ProjectChecklistHeaderUpdateRequest,
    current_user: User = Depends(require_permission("checklist:review")),
    db: AsyncSession = Depends(get_db),
) -> ProjectChecklistDetailResponse:
    """Updates checksheet Part No, Revision No, Review Date, linked DMP activity, or status."""
    checklist = await _load_checklist_with_tree(db, checklist_id)
    verify_plant_access(current_user, checklist.project.plant_location)

    if checklist.gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Gate {checklist.gate.gate_number} is already approved and locked.",
        )

    updates = payload.model_dump(exclude_unset=True)
    if "linked_dmp_activity_id" in updates and updates["linked_dmp_activity_id"] is not None:
        dmp_act = (
            await db.execute(
                select(DMPActivity).where(
                    DMPActivity.id == updates["linked_dmp_activity_id"],
                    DMPActivity.project_id == checklist.project_id,
                )
            )
        ).scalar_one_or_none()
        if not dmp_act:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Linked DMP activity not found in this project.",
            )

    for field, value in updates.items():
        setattr(checklist, field, value)

    await ChecklistService.recalculate_project_health(db, checklist.project_id)
    await db.commit()

    refreshed = await _load_checklist_with_tree(db, checklist_id)
    return ChecklistService.serialize_checklist_detail(
        refreshed, refreshed.gate.gate_number
    )


@router.patch(
    "/checklists/responses/{response_id}",
    response_model=ChecklistResponseOut,
)
async def evaluate_checklist_question(
    response_id: uuid.UUID,
    payload: ChecklistResponseUpdateRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permission("checklist:review")),
    db: AsyncSession = Depends(get_db),
) -> ChecklistResponseOut:
    """Evaluates a single checksheet question, enforces DMP-window delay checks, and raises OBS tickets."""
    stmt = (
        select(ChecklistResponse)
        .options(
            selectinload(ChecklistResponse.checklist).selectinload(
                ProjectChecklist.project
            ),
            selectinload(ChecklistResponse.checklist).selectinload(
                ProjectChecklist.gate
            ),
            selectinload(ChecklistResponse.observations).selectinload(
                Observation.assigned_to
            ),
        )
        .where(ChecklistResponse.id == response_id)
    )
    resp = (await db.execute(stmt)).scalar_one_or_none()
    if not resp:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Checksheet question row not found.",
        )

    checklist = resp.checklist
    gate = checklist.gate
    project = checklist.project
    verify_plant_access(current_user, project.plant_location)

    if gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Gate {gate.gate_number} ({gate.gate_name}) is locked after approval.",
        )

    if payload.status in ("CLOSED", "NA"):
        active_obs = [
            o for o in (resp.observations or []) if o.status in ("OPEN", "OVERDUE")
        ]
        if active_obs:
            ticket_list = ", ".join(o.ticket_number for o in active_obs)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot mark question {payload.status} while observation ticket(s) [{ticket_list}] remain open.",
            )

    today = datetime.now(timezone.utc).date()
    resp.status = payload.status
    if payload.mom_notes is not None:
        resp.mom_notes = payload.mom_notes.strip() or None
    resp.reviewed_by_id = current_user.id

    if not checklist.review_date:
        checklist.review_date = today

    created_obs: Optional[Observation] = None
    assignee: Optional[User] = None
    if payload.status == "OPEN" and payload.assigned_to_id and payload.target_date:
        assignee = (
            await db.execute(select(User).where(User.id == payload.assigned_to_id))
        ).scalar_one_or_none()
        if not assignee or assignee.is_deleted or not assignee.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Assigned user not found or inactive.",
            )

        ticket_no = await ChecklistService.generate_ticket_number(db)
        initial_obs_status = "OVERDUE" if payload.target_date < today else "OPEN"
        if initial_obs_status == "OVERDUE":
            resp.status = "OVERDUE"

        created_obs = Observation(
            ticket_number=ticket_no,
            project_id=project.id,
            gate_id=gate.id,
            checklist_id=checklist.id,
            response_id=resp.id,
            issue_description=(
                payload.issue_description.strip()
                if payload.issue_description
                else f"Non-conformance flagged on {checklist.sop_code} item #{resp.item_code}"
            ),
            action_plan=payload.action_plan.strip() if payload.action_plan else None,
            assigned_to_id=assignee.id,
            raised_by_id=current_user.id,
            target_date=payload.target_date,
            status=initial_obs_status,
        )
        db.add(created_obs)

    await db.flush()
    await ChecklistService.recalculate_project_health(db, project.id)
    await db.commit()

    if created_obs and assignee:
        background_tasks.add_task(
            EmailService.send_observation_assigned_alert,
            assignee_email=assignee.email,
            assignee_name=assignee.full_name,
            ticket_number=created_obs.ticket_number,
            project_code=project.project_code,
            customer_name=project.customer_name,
            model_name=project.model_name,
            plant_location=project.plant_location,
            sop_code=checklist.sop_code,
            item_code=resp.item_code,
            issue_description=created_obs.issue_description,
            target_date=created_obs.target_date.isoformat(),
            raised_by_name=current_user.full_name,
        )

    refreshed_chk = await _load_checklist_with_tree(db, checklist.id)
    detail = ChecklistService.serialize_checklist_detail(
        refreshed_chk, gate.gate_number
    )
    return next(r for r in detail.responses if r.id == resp.id)


@router.get("/checklists", response_model=GlobalChecklistsResponse)
async def list_all_checklists_hub(
    project_id: Optional[uuid.UUID] = Query(default=None),
    gate_number: Optional[int] = Query(default=None, ge=1, le=4),
    sop_code: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> GlobalChecklistsResponse:
    """Powers Checklists & Templates Hub with global KPI summary cards."""
    tpl_count = (
        await db.execute(
            select(func.count(ChecklistTemplate.id)).where(ChecklistTemplate.is_active.is_(True))
        )
    ).scalar_one()

    filters = []
    if current_user.role.name != "SUPER_ADMIN" and current_user.plant_location != "ALL":
        filters.append(Project.plant_location == current_user.plant_location)
    if project_id:
        filters.append(ProjectChecklist.project_id == project_id)
    if gate_number:
        filters.append(ProjectGate.gate_number == gate_number)
    if sop_code:
        filters.append(ProjectChecklist.sop_code == sop_code.strip().upper())
    if status_filter:
        filters.append(ProjectChecklist.status == status_filter.strip().upper())

    stmt = (
        select(ProjectChecklist)
        .join(Project, ProjectChecklist.project_id == Project.id)
        .join(ProjectGate, ProjectChecklist.gate_id == ProjectGate.id)
        .options(
            selectinload(ProjectChecklist.project),
            selectinload(ProjectChecklist.gate),
            selectinload(ProjectChecklist.linked_dmp_activity),
            selectinload(ProjectChecklist.verified_by),
            selectinload(ProjectChecklist.approved_by),
            selectinload(ProjectChecklist.responses).selectinload(ChecklistResponse.observations),
        )
        .where(*filters)
        .order_by(Project.project_code.asc(), ProjectGate.gate_number.asc(), ProjectChecklist.sop_code.asc())
    )
    rows = (await db.execute(stmt)).scalars().all()

    summaries = []
    completed_chk = 0
    total_open = 0
    total_overdue = 0
    total_na = 0

    for chk in rows:
        s = ChecklistService.serialize_checklist_summary(chk, chk.gate.gate_number)
        s.project_code = chk.project.project_code
        s.project_name = f"{chk.project.customer_name} {chk.project.model_name}"
        if s.open_count == 0 and s.overdue_count == 0 and s.closed_count > 0:
            completed_chk += 1
        total_open += s.open_count
        total_overdue += s.overdue_count
        total_na += s.na_count
        summaries.append(s)

    return GlobalChecklistsResponse(
        kpis=GlobalChecklistsKPIsOut(
            total_templates=tpl_count,
            assigned_checklists=len(summaries),
            completed_checklists=completed_chk,
            open_items=total_open,
            overdue_items=total_overdue,
            na_items=total_na,
        ),
        items=summaries,
    )


@router.post(
    "/checklist-templates",
    response_model=ChecklistTemplateOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_checklist_template(
    payload: ChecklistTemplateCreateRequest,
    current_user: User = Depends(require_permission("project:create")),
    db: AsyncSession = Depends(get_db),
) -> ChecklistTemplateOut:
    """Allows Admin / Super Admin to create custom SOP checksheet templates."""
    norm_code = payload.sop_code.strip().upper()
    dup = (
        await db.execute(select(ChecklistTemplate.id).where(ChecklistTemplate.sop_code == norm_code))
    ).scalar_one_or_none()
    if dup:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Checklist template '{norm_code}' already exists.",
        )

    tpl = ChecklistTemplate(
        sop_code=norm_code,
        title=payload.title.strip(),
        gate_number=payload.gate_number,
        checkpoint_key=payload.checkpoint_key.strip().upper(),
        is_active=True,
    )
    for idx, item in enumerate(payload.items, start=1):
        tpl.items.append(
            ChecklistTemplateItem(
                item_code=item.item_code.strip(),
                sort_order=idx,
                question_text=item.question_text.strip(),
                is_mandatory=item.is_mandatory,
            )
        )
    db.add(tpl)
    await db.commit()

    loaded = (
        await db.execute(
            select(ChecklistTemplate)
            .options(selectinload(ChecklistTemplate.items))
            .where(ChecklistTemplate.id == tpl.id)
        )
    ).scalar_one()
    return ChecklistTemplateOut.model_validate(loaded)