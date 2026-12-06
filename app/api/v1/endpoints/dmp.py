import uuid
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import (
    DMPActivity,
    Project,
    ProjectGate,
    ProjectMilestone,
)
from app.models.identity import Role, User
from app.schemas.apqp import (
    DMPActivityCreateRequest,
    DMPActivityOut,
    DMPActivitySignoffRequest,
    DMPActivityUpdateRequest,
    DMPPlanApproveRequest,
    DMPPlanSubmitRequest,
    DMPRevisionCreateRequest,
    DMPRevisionOut,
    MilestoneOut,
    MilestoneUpsertRequest,
    ProjectDMPResponse,
)
from app.services.dmp_service import (
    BASELINE_PLAN_FIELDS,
    DMPService,
    EXECUTION_FIELDS,
)
from app.services.email_service import EmailService

router = APIRouter(
    tags=["DMP & Gantt Engine"],
    dependencies=[Depends(api_rate_limiter)],
)


def _extract_client_ip(request: Request) -> str:
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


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


@router.get("/projects/{project_id}/dmp", response_model=ProjectDMPResponse)
async def get_project_dmp(
    project_id: uuid.UUID,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> ProjectDMPResponse:
    """Returns the complete Design Micro Plan (DMP) matrix with Maker/Checker/Approver sign-off state."""
    await _get_project_with_plant_check(db, project_id, current_user)
    return await DMPService.build_full_dmp_response(db, project_id)


@router.post("/projects/{project_id}/dmp/submit-plan", response_model=ProjectDMPResponse)
async def submit_dmp_baseline_plan(
    request: Request,
    project_id: uuid.UUID,
    payload: DMPPlanSubmitRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> ProjectDMPResponse:
    """Admin submits the completed planned DMP to Super Admin for final baseline approval."""
    project = await _get_project_with_plant_check(db, project_id, current_user)
    result = await DMPService.submit_dmp_plan(
        db=db,
        project_id=project_id,
        actor=current_user,
        remarks=payload.remarks,
        ip_address=_extract_client_ip(request),
    )

    sa_stmt = (
        select(User)
        .join(Role, User.role_id == Role.id)
        .where(
            Role.name == "SUPER_ADMIN",
            User.is_active.is_(True),
            User.is_deleted.is_(False),
        )
    )
    super_admins = (await db.execute(sa_stmt)).scalars().all()
    for sa in super_admins:
        background_tasks.add_task(
            EmailService.send_dmp_plan_submitted_alert,
            recipient_email=sa.email,
            recipient_name=sa.full_name,
            submitted_by_name=current_user.full_name,
            project_code=project.project_code,
            customer_name=project.customer_name,
            model_name=project.model_name,
            plant_location=project.plant_location,
        )

    return result


@router.post("/projects/{project_id}/dmp/approve-plan", response_model=ProjectDMPResponse)
async def approve_dmp_baseline_plan(
    request: Request,
    project_id: uuid.UUID,
    payload: DMPPlanApproveRequest,
    current_user: User = Depends(require_permission("dmp:plan_approve")),
    db: AsyncSession = Depends(get_db),
) -> ProjectDMPResponse:
    """Super Admin approves and protects the final planned DMP baseline."""
    await _get_project_with_plant_check(db, project_id, current_user)
    return await DMPService.approve_dmp_plan(
        db=db,
        project_id=project_id,
        approver=current_user,
        remarks=payload.remarks,
        ip_address=_extract_client_ip(request),
    )


@router.post(
    "/projects/{project_id}/dmp/activities",
    response_model=DMPActivityOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_dmp_activity(
    project_id: uuid.UUID,
    payload: DMPActivityCreateRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> DMPActivityOut:
    """Adds a custom engineering activity row to a Gate."""
    project = await _get_project_with_plant_check(db, project_id, current_user)
    DMPService.assert_can_edit_plan(project, current_user)

    gate = (
        await db.execute(
            select(ProjectGate).where(
                ProjectGate.project_id == project.id,
                ProjectGate.gate_number == payload.gate_number,
            )
        )
    ).scalar_one_or_none()
    if not gate:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Gate {payload.gate_number} not found for this project.",
        )

    if gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot add activities to Gate {payload.gate_number} because it is already closed.",
        )

    max_sno = (
        await db.execute(
            select(func.coalesce(func.max(DMPActivity.serial_no), 0)).where(
                DMPActivity.gate_id == gate.id
            )
        )
    ).scalar_one()

    new_act = DMPActivity(
        project_id=project.id,
        gate_id=gate.id,
        serial_no=max_sno + 1,
        apqp_sno=payload.apqp_sno,
        activity_name=payload.activity_name.strip(),
        department=payload.department.strip().upper(),
        is_applicable=payload.is_applicable,
        is_mandatory=payload.is_mandatory,
        owner_user_id=payload.owner_user_id or project.responsible_dsn_id,
        depends_on_activity_id=payload.depends_on_activity_id,
        plan_start_date=payload.plan_start_date,
        plan_end_date=payload.plan_end_date,
        document_url=payload.document_url,
        remarks=payload.remarks,
    )
    new_act.status = DMPService.derive_activity_status(new_act)

    db.add(new_act)
    await db.flush()
    await DMPService.sync_gate_rag_from_dmp(db, gate)
    await db.commit()

    loaded = (
        await db.execute(
            select(DMPActivity)
            .options(
                selectinload(DMPActivity.owner),
                selectinload(DMPActivity.checker),
                selectinload(DMPActivity.approver),
                selectinload(DMPActivity.depends_on),
                selectinload(DMPActivity.linked_checklists),
            )
            .where(DMPActivity.id == new_act.id)
        )
    ).scalar_one()
    return DMPService.serialize_activity(loaded, gate.gate_number, project)


@router.patch("/dmp/activities/{activity_id}", response_model=DMPActivityOut)
async def update_dmp_activity(
    activity_id: uuid.UUID,
    payload: DMPActivityUpdateRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> DMPActivityOut:
    """Updates baseline dates or execution progress with baseline protection and ownership checks."""
    stmt = (
        select(DMPActivity)
        .options(
            selectinload(DMPActivity.owner),
            selectinload(DMPActivity.checker),
            selectinload(DMPActivity.approver),
            selectinload(DMPActivity.depends_on),
            selectinload(DMPActivity.linked_checklists),
            selectinload(DMPActivity.gate).selectinload(ProjectGate.project),
        )
        .where(DMPActivity.id == activity_id)
    )
    activity = (await db.execute(stmt)).scalar_one_or_none()
    if not activity:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="DMP activity not found."
        )

    gate = activity.gate
    project = gate.project
    verify_plant_access(current_user, project.plant_location)

    if gate.status == "LOCKED":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Gate {gate.gate_number} ({gate.gate_name}) is LOCKED until Gate {gate.gate_number - 1} is approved.",
        )

    if gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Gate {gate.gate_number} ({gate.gate_name}) is locked after approval and cannot be modified.",
        )

    update_fields = payload.model_dump(exclude_unset=True)
    touched_keys = set(update_fields.keys())

    if touched_keys & (BASELINE_PLAN_FIELDS | {"owner_user_id"}):
        DMPService.assert_can_edit_plan(project, current_user)

    if touched_keys & EXECUTION_FIELDS:
        DMPService.assert_can_execute_activity(project, activity, current_user)

        if activity.depends_on and activity.depends_on.is_applicable:
            if activity.depends_on.status not in ("COMPLETED", "CLOSED_WITH_DELAY", "NA"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Dependency lock: Predecessor activity '{activity.depends_on.activity_name}' must be completed first.",
                )

    explicit_status: Optional[str] = update_fields.pop("status", None)

    for field, value in update_fields.items():
        if field == "department" and isinstance(value, str):
            value = value.strip().upper()
        setattr(activity, field, value)

    if (
        activity.plan_start_date
        and activity.plan_end_date
        and activity.plan_end_date < activity.plan_start_date
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="plan_end_date cannot be earlier than plan_start_date.",
        )

    if (
        activity.actual_start_date
        and activity.actual_end_date
        and activity.actual_end_date < activity.actual_start_date
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="actual_end_date cannot be earlier than actual_start_date.",
        )

    if explicit_status == "NA":
        activity.is_applicable = False

    activity.status = DMPService.derive_activity_status(
        activity, explicit_status=explicit_status
    )

    await DMPService.sync_gate_rag_from_dmp(db, gate)
    await db.commit()

    refreshed = (
        await db.execute(
            select(DMPActivity)
            .options(
                selectinload(DMPActivity.owner),
                selectinload(DMPActivity.checker),
                selectinload(DMPActivity.approver),
                selectinload(DMPActivity.depends_on),
                selectinload(DMPActivity.linked_checklists),
            )
            .where(DMPActivity.id == activity.id)
        )
    ).scalar_one()
    return DMPService.serialize_activity(refreshed, gate.gate_number, project)


@router.post("/dmp/activities/{activity_id}/signoff", response_model=DMPActivityOut)
async def signoff_dmp_activity(
    activity_id: uuid.UUID,
    payload: DMPActivitySignoffRequest,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> DMPActivityOut:
    """
    Executes the 3-stage Activity Deliverable Sign-Off Chain:
      MAKER_SUBMIT -> CHECKER_VERIFY -> APPROVER_APPROVE (or REJECT_TO_MAKER).
    """
    stmt = (
        select(DMPActivity)
        .options(selectinload(DMPActivity.gate).selectinload(ProjectGate.project))
        .where(DMPActivity.id == activity_id)
    )
    act = (await db.execute(stmt)).scalar_one_or_none()
    if not act:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="DMP activity not found.")

    verify_plant_access(current_user, act.gate.project.plant_location)
    return await DMPService.process_activity_signoff(
        db=db,
        activity_id=activity_id,
        action=payload.action,
        actor=current_user,
        remarks=payload.remarks,
    )


@router.post("/projects/{project_id}/milestones", response_model=MilestoneOut)
async def upsert_project_milestone(
    project_id: uuid.UUID,
    payload: MilestoneUpsertRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> MilestoneOut:
    """Pins or updates Customer OTS or Minda internal milestones."""
    project = await _get_project_with_plant_check(db, project_id, current_user)
    if payload.plan_date is not None:
        DMPService.assert_can_edit_plan(project, current_user)
    if payload.actual_date is not None:
        DMPService.assert_can_execute_activity(project, None, current_user)

    normalized_code = payload.milestone_code.strip().upper()
    stmt = select(ProjectMilestone).where(
        ProjectMilestone.project_id == project.id,
        ProjectMilestone.track == payload.track,
        ProjectMilestone.milestone_code == normalized_code,
    )
    milestone = (await db.execute(stmt)).scalar_one_or_none()

    if milestone:
        milestone.milestone_label = payload.milestone_label.strip()
        if payload.plan_date is not None:
            milestone.plan_date = payload.plan_date
        if payload.actual_date is not None:
            milestone.actual_date = payload.actual_date
        if payload.status is not None:
            milestone.status = payload.status
        if payload.remarks is not None:
            milestone.remarks = payload.remarks
    else:
        milestone = ProjectMilestone(
            project_id=project.id,
            track=payload.track,
            milestone_code=normalized_code,
            milestone_label=payload.milestone_label.strip(),
            plan_date=payload.plan_date,
            actual_date=payload.actual_date,
            status=payload.status or "PENDING",
            remarks=payload.remarks,
        )
        db.add(milestone)

    await db.commit()
    await db.refresh(milestone)
    return DMPService.serialize_milestone(milestone)


@router.post(
    "/projects/{project_id}/dmp/revisions",
    response_model=DMPRevisionOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_dmp_revision_snapshot(
    project_id: uuid.UUID,
    payload: DMPRevisionCreateRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> DMPRevisionOut:
    """Freezes the current DMP schedule and milestones as an incremented formal revision."""
    project = await _get_project_with_plant_check(db, project_id, current_user)
    DMPService.assert_can_edit_plan(project, current_user)
    return await DMPService.create_revision_snapshot(
        db=db,
        project_id=project_id,
        prepared_by_id=current_user.id,
        revision_note=payload.revision_note,
        revision_date=payload.revision_date,
        verified_by_id=payload.verified_by_id,
        approved_by_id=payload.approved_by_id,
    )