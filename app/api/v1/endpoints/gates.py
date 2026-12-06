import uuid
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import GateTransitionLog, Project, ProjectGate
from app.models.identity import User
from app.schemas.apqp import UserRefOut
from app.schemas.gate_dashboard import (
    GateApprovalActionResponse,
    GateApproveRequest,
    GateDeviationCreateRequest,
    GateDeviationOut,
    GateDeviationReviewRequest,
    GateReadinessResponse,
    GateRevokeApprovalRequest,
    GateTransitionLogOut,
)
from app.services.email_service import EmailService
from app.services.gatekeeper_service import GateTransitionManager

router = APIRouter(
    prefix="/projects/{project_id}/gates/{gate_number}",
    tags=["Gatekeeper & Approvals"],
    dependencies=[Depends(api_rate_limiter)],
)


def _extract_client_ip(request: Request) -> str:
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def _verify_project_plant(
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


@router.get("/readiness", response_model=GateReadinessResponse)
async def get_gate_readiness(
    project_id: uuid.UUID,
    gate_number: int,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> GateReadinessResponse:
    """Runs a live compliance diagnostic including within-gate open-point lock and active deviations."""
    await _verify_project_plant(db, project_id, current_user)
    readiness = await GateTransitionManager.evaluate_gate_readiness(
        db, project_id, gate_number
    )
    await db.commit()
    return readiness


@router.post(
    "/deviations",
    response_model=GateDeviationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_gate_deviation(
    request: Request,
    project_id: uuid.UUID,
    gate_number: int,
    payload: GateDeviationCreateRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> GateDeviationOut:
    """Logs a controlled Gate Deviation request (DEV-YYYY-XXXX) with mitigation plan and expiry date."""
    await _verify_project_plant(db, project_id, current_user)
    return await GateTransitionManager.create_gate_deviation(
        db=db,
        project_id=project_id,
        gate_number=gate_number,
        payload=payload,
        actor=current_user,
        ip_address=_extract_client_ip(request),
    )


@router.patch(
    "/deviations/{deviation_id}/review",
    response_model=GateDeviationOut,
)
async def review_gate_deviation(
    request: Request,
    project_id: uuid.UUID,
    gate_number: int,
    deviation_id: uuid.UUID,
    payload: GateDeviationReviewRequest,
    current_user: User = Depends(require_permission("gate:approve_admin1")),
    db: AsyncSession = Depends(get_db),
) -> GateDeviationOut:
    """Approves or rejects a Gate Deviation; approved deviations waive matching open-point gate locks until expiry."""
    await _verify_project_plant(db, project_id, current_user)
    return await GateTransitionManager.review_gate_deviation(
        db=db,
        deviation_id=deviation_id,
        payload=payload,
        approver=current_user,
        ip_address=_extract_client_ip(request),
    )


@router.post("/submit-for-approval", response_model=GateReadinessResponse)
async def submit_gate_to_upline(
    request: Request,
    project_id: uuid.UUID,
    gate_number: int,
    payload: GateApproveRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> GateReadinessResponse:
    """Assigned project engineer submits an unlocked, 100%-complete Gate to upline for sign-off."""
    project = await _verify_project_plant(db, project_id, current_user)
    readiness, upline = await GateTransitionManager.submit_gate_for_approval(
        db=db,
        project_id=project_id,
        gate_number=gate_number,
        actor=current_user,
        remarks=payload.remarks,
        ip_address=_extract_client_ip(request),
    )

    if upline and not upline.is_deleted and upline.is_active:
        background_tasks.add_task(
            EmailService.send_gate_submitted_for_upline_alert,
            upline_email=upline.email,
            upline_name=upline.full_name,
            engineer_name=current_user.full_name,
            project_code=project.project_code,
            customer_name=project.customer_name,
            model_name=project.model_name,
            gate_number=gate_number,
            gate_name=readiness.gate_name,
        )

    return readiness


@router.post("/approve-admin1", response_model=GateApprovalActionResponse)
async def approve_gate_admin1(
    request: Request,
    project_id: uuid.UUID,
    gate_number: int,
    payload: GateApproveRequest,
    current_user: User = Depends(require_permission("gate:approve_admin1")),
    db: AsyncSession = Depends(get_db),
) -> GateApprovalActionResponse:
    """Applies primary verifier (Admin 1 / Upline) digital signature."""
    await _verify_project_plant(db, project_id, current_user)
    return await GateTransitionManager.apply_admin_approval(
        db=db,
        project_id=project_id,
        gate_number=gate_number,
        approver=current_user,
        approval_slot="ADMIN_1",
        remarks=payload.remarks,
        ip_address=_extract_client_ip(request),
    )


@router.post("/approve-admin2", response_model=GateApprovalActionResponse)
async def approve_gate_admin2(
    request: Request,
    project_id: uuid.UUID,
    gate_number: int,
    payload: GateApproveRequest,
    current_user: User = Depends(require_permission("gate:approve_admin2")),
    db: AsyncSession = Depends(get_db),
) -> GateApprovalActionResponse:
    """Applies final approver (Admin 2 / Super Admin) digital signature and unlocks next gate."""
    await _verify_project_plant(db, project_id, current_user)
    return await GateTransitionManager.apply_admin_approval(
        db=db,
        project_id=project_id,
        gate_number=gate_number,
        approver=current_user,
        approval_slot="ADMIN_2",
        remarks=payload.remarks,
        ip_address=_extract_client_ip(request),
    )


@router.post("/revoke-approval", response_model=GateReadinessResponse)
async def revoke_gate_approval(
    request: Request,
    project_id: uuid.UUID,
    gate_number: int,
    payload: GateRevokeApprovalRequest,
    current_user: User = Depends(require_permission("gate:approve_admin1")),
    db: AsyncSession = Depends(get_db),
) -> GateReadinessResponse:
    """Revokes pending Admin 1 or Admin 2 signature prior to final gate completion."""
    await _verify_project_plant(db, project_id, current_user)
    return await GateTransitionManager.revoke_pending_approval(
        db=db,
        project_id=project_id,
        gate_number=gate_number,
        actor=current_user,
        target_role=payload.target_role,
        reason=payload.reason,
        ip_address=_extract_client_ip(request),
    )


@router.get("/logs", response_model=list[GateTransitionLogOut])
async def list_gate_transition_logs(
    project_id: uuid.UUID,
    gate_number: int,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> list[GateTransitionLogOut]:
    """Returns the immutable audit log of sign-offs, plan approvals, deviations, gate unlocks, and blocked attempts."""
    await _verify_project_plant(db, project_id, current_user)

    gate = (
        await db.execute(
            select(ProjectGate).where(
                ProjectGate.project_id == project_id,
                ProjectGate.gate_number == gate_number,
            )
        )
    ).scalar_one_or_none()
    if not gate:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Gate not found."
        )

    stmt = (
        select(GateTransitionLog)
        .options(selectinload(GateTransitionLog.actor))
        .where(GateTransitionLog.gate_id == gate.id)
        .order_by(GateTransitionLog.created_at.desc())
    )
    logs = (await db.execute(stmt)).scalars().all()

    return [
        GateTransitionLogOut(
            id=entry.id,
            gate_number=gate.gate_number,
            gate_name=gate.gate_name,
            action=entry.action,
            actor=UserRefOut.model_validate(entry.actor) if entry.actor else None,
            blocking_reasons=entry.blocking_reasons or [],
            ip_address=entry.ip_address,
            created_at=entry.created_at,
        )
        for entry in logs
    ]