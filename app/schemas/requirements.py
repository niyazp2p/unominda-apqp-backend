import uuid
from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

RequirementCategory = Literal[
    "ENGINEERING",
    "TOOLING",
    "MATERIAL",
    "REGULATORY",
    "PACKAGING",
    "COSTING",
]
RequirementPriority = Literal["HIGH", "MEDIUM", "LOW"]
RequirementStatus = Literal[
    "DRAFT",
    "PENDING_REVIEW",
    "IN_REVIEW",
    "APPROVED",
    "REJECTED",
    "ARCHIVED",
]


class UserBrief(BaseModel):
    id: uuid.UUID
    employee_id: str
    full_name: str
    email: str

    model_config = {"from_attributes": True}


class RequirementCreateRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=255)
    description: Optional[str] = Field(default=None, max_length=4000)
    part_number_ref: Optional[str] = Field(default=None, max_length=100)
    category: RequirementCategory = "ENGINEERING"
    priority: RequirementPriority = "MEDIUM"
    submit_immediately: bool = Field(
        default=True,
        description="If true, creates as PENDING_REVIEW; if false, saves as DRAFT.",
    )
    assigned_reviewer_id: Optional[uuid.UUID] = None
    target_due_date: Optional[date] = None


class RequirementUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=3, max_length=255)
    description: Optional[str] = Field(default=None, max_length=4000)
    part_number_ref: Optional[str] = Field(default=None, max_length=100)
    category: Optional[RequirementCategory] = None
    priority: Optional[RequirementPriority] = None
    assigned_reviewer_id: Optional[uuid.UUID] = None
    target_due_date: Optional[date] = None
    submit_for_review: Optional[bool] = Field(
        default=None,
        description="Set true when editing a DRAFT to transition it into PENDING_REVIEW.",
    )


class RequirementReviewRequest(BaseModel):
    decision: Literal["IN_REVIEW", "APPROVED", "REJECTED"]
    remarks: Optional[str] = Field(default=None, max_length=2000)


class RequirementConvertRequest(BaseModel):
    create_dmp_activity: bool = Field(
        default=True,
        description="When true, spawns a tracked DMP activity in the selected gate.",
    )
    target_gate_number: int = Field(default=1, ge=1, le=4)
    owner_user_id: Optional[uuid.UUID] = None
    plan_start_date: Optional[date] = None
    plan_end_date: Optional[date] = None
    remarks: Optional[str] = Field(default=None, max_length=1000)


class RequirementArchiveRequest(BaseModel):
    archive: bool = Field(
        ...,
        description="True moves requirement to ARCHIVED; False restores it to DRAFT.",
    )
    remarks: Optional[str] = Field(default=None, max_length=500)


class RequirementOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    req_code: str
    title: str
    description: Optional[str] = None
    part_number_ref: Optional[str] = None
    category: str
    priority: str
    status: str
    is_converted: bool
    converted_dmp_activity_id: Optional[uuid.UUID] = None
    converted_at: Optional[datetime] = None
    requested_by: UserBrief
    assigned_reviewer: Optional[UserBrief] = None
    reviewed_by: Optional[UserBrief] = None
    review_remarks: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    requested_on: date
    target_due_date: Optional[date] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class PaginatedRequirementsResponse(BaseModel):
    items: List[RequirementOut]
    total: int
    page: int
    page_size: int
    total_pages: int


class RequirementAuditLogOut(BaseModel):
    id: uuid.UUID
    action: str
    from_status: Optional[str] = None
    to_status: Optional[str] = None
    actor: UserBrief
    remarks: Optional[str] = None
    metadata_json: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Overview Dashboard Analytics Contracts
# ---------------------------------------------------------------------------


class KPIMetricCard(BaseModel):
    count: int
    delta_pct: float = Field(
        description="Percentage change vs preceding 30-day window (e.g., +12.0 or -5.0)"
    )


class RequirementsTrendPoint(BaseModel):
    date: str  # YYYY-MM-DD
    label: str  # e.g. "Oct 5"
    count: int


class RequirementStatusSlice(BaseModel):
    status: str
    label: str
    count: int
    percentage: float

class RequirementActivityLinkageOut(BaseModel):
    total_planned_activity: int
    on_time_completed: int
    closed_with_delay: int
    overdue: int

class RequirementsOverviewResponse(BaseModel):
    project_id: uuid.UUID
    project_code: str
    trend_days: int
    kpis: Dict[str, KPIMetricCard]
    trend_series: List[RequirementsTrendPoint]
    status_breakdown: List[RequirementStatusSlice]
    recent_requirements: List[RequirementOut]
    activity_linkage: RequirementActivityLinkageOut