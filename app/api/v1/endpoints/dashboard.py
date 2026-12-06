from typing import Optional
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.identity import User
from app.schemas.gate_dashboard import EQReflectionResponse, MasterMatrixResponse
from app.services.dashboard_service import DashboardService

router = APIRouter(
    prefix="/dashboard",
    tags=["Executive Master Matrix & EQ"],
    dependencies=[Depends(api_rate_limiter)],
)


def _resolve_plant_scope(current_user: User, plant_location: Optional[str]) -> str:
    if plant_location and plant_location.strip():
        target_scope = plant_location.strip().upper()
        if target_scope != "ALL":
            verify_plant_access(current_user, target_scope)
        elif current_user.role.name != "SUPER_ADMIN" and current_user.plant_location != "ALL":
            target_scope = current_user.plant_location
        return target_scope

    return (
        "ALL"
        if current_user.role.name == "SUPER_ADMIN"
        else current_user.plant_location
    )


@router.get("/master-matrix", response_model=MasterMatrixResponse)
async def get_master_matrix_dashboard(
    plant_location: Optional[str] = Query(
        default=None,
        description="Optional plant filter (e.g., BWL, GUJ, SUK). Defaults to user's assigned plant or ALL.",
    ),
    refresh: bool = Query(
        default=False,
        description="Set true to bypass Redis cache and force live PostgreSQL roll-up",
    ),
    current_user: User = Depends(require_permission("dashboard:view")),
    db: AsyncSession = Depends(get_db),
) -> MasterMatrixResponse:
    """Returns the complete Uno Minda Master Matrix Dashboard."""
    target_scope = _resolve_plant_scope(current_user, plant_location)
    return await DashboardService.get_master_matrix(
        db=db,
        plant_scope=target_scope,
        bypass_cache=refresh,
    )


@router.get("/eq-reflection", response_model=EQReflectionResponse)
async def get_eq_reflection_dashboard(
    plant_location: Optional[str] = Query(
        default=None,
        description="Optional plant filter (e.g., BWL, GUJ, SUK). Defaults to user's assigned plant or ALL.",
    ),
    customer_name: Optional[str] = Query(
        default=None,
        description="Optional OEM customer filter (e.g., MSIL, TKML, SMG, M&M)",
    ),
    refresh: bool = Query(
        default=False,
        description="Set true to bypass Redis cache and force live PostgreSQL roll-up",
    ),
    current_user: User = Depends(require_permission("dashboard:view")),
    db: AsyncSession = Depends(get_db),
) -> EQReflectionResponse:
    """
    Returns the Executive EQ Reflection & Performance Dashboard:
      - Total projects & Customer-wise breakdown (MSIL, TKML, SMG, M&M)
      - Activity status totals + Checksheet-vs-DMP timeline delay count
      - Customer-wise, Project-wise, and Person-wise performance scorecards
    """
    target_scope = _resolve_plant_scope(current_user, plant_location)
    return await DashboardService.get_eq_reflection(
        db=db,
        plant_scope=target_scope,
        customer_filter=customer_name,
        bypass_cache=refresh,
    )