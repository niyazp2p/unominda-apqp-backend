import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import Project
from app.models.identity import User
from app.models.lab import LabTestOrder
from app.schemas.lab import (
    LabMicroplanCreateRequest,
    LabMicroplanDetailResponse,
    LabMonitoringDashboardResponse,
    LabTestOrderCreateRequest,
    LabTestOrderOut,
    LabTestOrderUpdateRequest,
)
from app.services.lab_service import LabTestingService

router = APIRouter(
    tags=["Lab Microplan & Testing"],
    dependencies=[Depends(api_rate_limiter)],
)


async def _get_project_checked(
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


@router.get("/lab/dashboard", response_model=LabMonitoringDashboardResponse)
async def get_lab_monitoring_dashboard(
    plant_location: Optional[str] = Query(
        default=None,
        description="Optional plant filter (BWL, GUJ, SUK, or ALL)",
    ),
    refresh: bool = Query(
        default=False,
        description="Set true to bypass Redis cache and force live calculation",
    ),
    current_user: User = Depends(require_permission("dashboard:view")),
    db: AsyncSession = Depends(get_db),
) -> LabMonitoringDashboardResponse:
    """
    Lab Testing Monitoring Dashboard sliced by:
      - Total Overall
      - Project-Wise
      - Customer-Wise
    across Planned Test, Completed on Time, In-Process, Complete with Delay, and Overdue.
    """
    if plant_location and plant_location.strip():
        target_scope = plant_location.strip().upper()
        if target_scope != "ALL":
            verify_plant_access(current_user, target_scope)
        elif current_user.role.name != "SUPER_ADMIN" and current_user.plant_location != "ALL":
            target_scope = current_user.plant_location
    else:
        target_scope = (
            "ALL"
            if current_user.role.name == "SUPER_ADMIN"
            else current_user.plant_location
        )

    return await LabTestingService.get_monitoring_dashboard(
        db=db,
        plant_scope=target_scope,
        bypass_cache=refresh,
    )


@router.post(
    "/projects/{project_id}/lab/microplan",
    response_model=LabMicroplanDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def initialize_or_sync_lab_microplan(
    project_id: uuid.UUID,
    payload: LabMicroplanCreateRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> LabMicroplanDetailResponse:
    """Creates or re-syncs a project's Lab Microplan using time-frame inputs from the DMP."""
    project = await _get_project_checked(db, project_id, current_user)
    return await LabTestingService.create_or_sync_microplan(
        db=db,
        project=project,
        payload=payload,
        actor=current_user,
    )


@router.get(
    "/projects/{project_id}/lab/microplan",
    response_model=LabMicroplanDetailResponse,
)
async def get_project_lab_microplan(
    project_id: uuid.UUID,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> LabMicroplanDetailResponse:
    """Retrieves the project's Lab Microplan, DMP timeline windows, and all Lab Test Orders."""
    project = await _get_project_checked(db, project_id, current_user)
    return await LabTestingService.get_project_microplan(db, project)


@router.post(
    "/projects/{project_id}/lab/tests",
    response_model=LabTestOrderOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_lab_test_order(
    project_id: uuid.UUID,
    payload: LabTestOrderCreateRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> LabTestOrderOut:
    """Adds a planned Lab Test Order linked to a DMP activity window."""
    project = await _get_project_checked(db, project_id, current_user)
    return await LabTestingService.add_test_order(
        db=db,
        project=project,
        payload=payload,
        actor=current_user,
    )


@router.patch("/lab/tests/{test_id}", response_model=LabTestOrderOut)
async def update_lab_test_order(
    test_id: uuid.UUID,
    payload: LabTestOrderUpdateRequest,
    current_user: User = Depends(require_permission("dmp:write")),
    db: AsyncSession = Depends(get_db),
) -> LabTestOrderOut:
    """Updates lab test execution dates, result verdict (PASS/FAIL), or test report URL."""
    stmt = (
        select(LabTestOrder)
        .options(selectinload(LabTestOrder.project))
        .where(LabTestOrder.id == test_id)
    )
    order = (await db.execute(stmt)).scalar_one_or_none()
    if not order:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Lab test order not found."
        )

    verify_plant_access(current_user, order.project.plant_location)
    return await LabTestingService.update_test_order(
        db=db,
        order=order,
        payload=payload,
        actor=current_user,
    )