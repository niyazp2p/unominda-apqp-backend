import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, model_validator


# ---------------------------------------------------------------------------
# Shared User & Gate Summaries
# ---------------------------------------------------------------------------


class UserRefOut(BaseModel):
    id: uuid.UUID
    employee_id: str
    full_name: str
    email: str

    model_config = {"from_attributes": True}


class ProjectGateSummaryOut(BaseModel):
    id: uuid.UUID
    gate_number: int
    gate_code: str
    gate_name: str
    status: str
    rag_indicator: str
    submitted_by: Optional[UserRefOut] = None
    submitted_for_approval_at: Optional[datetime] = None
    admin1_approved_by: Optional[UserRefOut] = None
    admin1_approved_at: Optional[datetime] = None
    admin2_approved_by: Optional[UserRefOut] = None
    admin2_approved_at: Optional[datetime] = None
    unlocked_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    has_open_points: bool = False
    is_gate_locked: bool = False
    lock_reason: Optional[str] = None


# ---------------------------------------------------------------------------
# Project Master & DMP Baseline Governance Schemas
# ---------------------------------------------------------------------------


class ProjectCreateRequest(BaseModel):
    project_code: Optional[str] = Field(
        default=None,
        max_length=50,
        description="Optional unique code (auto-generated as PRJ-YYYY-XXXX if omitted)",
    )
    development_type: Literal["FMS", "BTP"] = Field(
        default="BTP",
        description="FMS (Full Model Service) or BTP (Build To Print)",
    )
    customer_name: str = Field(..., min_length=2, max_length=100, examples=["MSIL"])
    model_name: str = Field(..., min_length=1, max_length=100, examples=["Y43"])
    customer_part_numbers: List[str] = Field(
        default_factory=list,
        examples=[["83911-55T00-ZAM", "83921-55T00-ZAM"]],
    )
    customer_product_names: List[str] = Field(
        default_factory=list,
        examples=[["RR END SPOILER KIT"]],
    )
    minda_product_names: List[str] = Field(
        default_factory=list,
        examples=[["Y43 ROOF END SPOILER"]],
    )
    umkl_code: Optional[str] = Field(default=None, max_length=100, examples=["A42103/4/5/6-000800"])
    plant_location: str = Field(default="BWL", min_length=2, max_length=50, examples=["BWL"])
    category: Literal["A1", "G3", "AS"] = Field(default="A1")
    mds_release_status: Literal["RELEASED", "RE_CHECK", "NOT_RELEASED"] = Field(
        default="NOT_RELEASED"
    )
    mds_release_date: Optional[date] = None
    microplan_release_date: Optional[date] = None
    responsible_dsn_id: uuid.UUID = Field(
        ..., description="Primary Design Engineer / Project Owner UUID"
    )
    team_id: Optional[uuid.UUID] = Field(
        default=None, description="Assigned Cross-Functional Team (CFT) UUID"
    )


class ProjectUpdateRequest(BaseModel):
    development_type: Optional[Literal["FMS", "BTP"]] = None
    customer_name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    model_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    customer_part_numbers: Optional[List[str]] = None
    customer_product_names: Optional[List[str]] = None
    minda_product_names: Optional[List[str]] = None
    umkl_code: Optional[str] = Field(default=None, max_length=100)
    category: Optional[Literal["A1", "G3", "AS"]] = None
    mds_release_status: Optional[Literal["RELEASED", "RE_CHECK", "NOT_RELEASED"]] = None
    mds_release_date: Optional[date] = None
    microplan_release_date: Optional[date] = None
    responsible_dsn_id: Optional[uuid.UUID] = None
    team_id: Optional[uuid.UUID] = None
    overall_status: Optional[
        Literal["ON_TIME", "IN_PROGRESS", "DELAYED", "POSTPONED", "CLOSED_WITH_DELAY", "RELEASED"]
    ] = None


class DMPPlanSubmitRequest(BaseModel):
    remarks: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="Notes from Admin when submitting planned DMP to Super Admin",
    )


class DMPPlanApproveRequest(BaseModel):
    remarks: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="Final baseline approval notes from Super Admin",
    )


class ProjectSummaryOut(BaseModel):
    id: uuid.UUID
    project_code: str
    development_type: str
    customer_name: str
    model_name: str
    customer_part_numbers: List[str]
    customer_product_names: List[str]
    minda_product_names: List[str]
    umkl_code: Optional[str] = None
    plant_location: str
    category: str
    mds_release_status: str
    mds_release_date: Optional[date] = None
    microplan_release_date: Optional[date] = None
    responsible_dsn: UserRefOut
    team_id: Optional[uuid.UUID] = None
    team_name: Optional[str] = None
    dmp_plan_status: str
    dmp_plan_submitted_by: Optional[UserRefOut] = None
    dmp_plan_submitted_at: Optional[datetime] = None
    dmp_plan_approved_by: Optional[UserRefOut] = None
    dmp_plan_approved_at: Optional[datetime] = None
    dmp_plan_approval_remarks: Optional[str] = None
    current_gate_number: int
    current_gate_name: str
    overall_status: str
    project_rating: Decimal
    project_grade: str
    created_at: datetime
    updated_at: datetime


class PaginatedProjectsResponse(BaseModel):
    items: List[ProjectSummaryOut]
    total: int
    page: int
    page_size: int
    total_pages: int


# ---------------------------------------------------------------------------
# Gantt & DMP Schemas
# ---------------------------------------------------------------------------


class WeekBucketOut(BaseModel):
    key: str = Field(..., examples=["2026-03-W2"])
    year: int = Field(..., examples=[2026])
    month: int = Field(..., examples=[3])
    month_label: str = Field(..., examples=["Mar-26"])
    week_of_month: int = Field(..., ge=1, le=4, examples=[2])
    week_label: str = Field(..., examples=["W2"])


class MilestoneUpsertRequest(BaseModel):
    track: Literal["CUSTOMER_OTS", "MINDA_INTERNAL"]
    milestone_code: str = Field(..., min_length=2, max_length=40, examples=["T0_T1"])
    milestone_label: str = Field(..., min_length=2, max_length=120, examples=["T0 & T1"])
    plan_date: Optional[date] = None
    actual_date: Optional[date] = None
    status: Optional[Literal["PENDING", "ON_TIME", "DELAYED", "COMPLETED"]] = None
    remarks: Optional[str] = Field(default=None, max_length=255)


class MilestoneOut(BaseModel):
    id: uuid.UUID
    track: str
    milestone_code: str
    milestone_label: str
    plan_date: Optional[date] = None
    actual_date: Optional[date] = None
    plan_week: Optional[WeekBucketOut] = None
    actual_week: Optional[WeekBucketOut] = None
    slip_days: Optional[int] = None
    status: str
    remarks: Optional[str] = None


class DMPActivityCreateRequest(BaseModel):
    gate_number: int = Field(..., ge=1, le=4)
    apqp_sno: Optional[str] = Field(default=None, max_length=20)
    activity_name: str = Field(..., min_length=2, max_length=255)
    department: str = Field(default="DESIGN", max_length=60)
    is_applicable: bool = Field(default=True)
    is_mandatory: bool = Field(default=True)
    owner_user_id: Optional[uuid.UUID] = None
    depends_on_activity_id: Optional[uuid.UUID] = None
    plan_start_date: Optional[date] = None
    plan_end_date: Optional[date] = None
    document_url: Optional[str] = Field(default=None, max_length=500)
    remarks: Optional[str] = None

    @model_validator(mode="after")
    def validate_dates(self) -> "DMPActivityCreateRequest":
        if (
            self.plan_start_date
            and self.plan_end_date
            and self.plan_end_date < self.plan_start_date
        ):
            raise ValueError("plan_end_date cannot be earlier than plan_start_date.")
        return self


class DMPActivityUpdateRequest(BaseModel):
    apqp_sno: Optional[str] = Field(default=None, max_length=20)
    activity_name: Optional[str] = Field(default=None, min_length=2, max_length=255)
    department: Optional[str] = Field(default=None, max_length=60)
    is_applicable: Optional[bool] = Field(
        default=None,
        description="Set false to mark activity N/A on the DMP sheet",
    )
    owner_user_id: Optional[uuid.UUID] = None
    depends_on_activity_id: Optional[uuid.UUID] = None
    plan_start_date: Optional[date] = None
    plan_end_date: Optional[date] = None
    actual_start_date: Optional[date] = None
    actual_end_date: Optional[date] = None
    progress_pct: Optional[int] = Field(default=None, ge=0, le=100)
    is_blocker: Optional[bool] = None
    blocker_reason: Optional[str] = Field(default=None, max_length=500)
    document_url: Optional[str] = Field(default=None, max_length=500)
    status: Optional[
        Literal[
            "NOT_STARTED",
            "IN_PROGRESS",
            "COMPLETED",
            "DELAYED",
            "POSTPONED",
            "CLOSED_WITH_DELAY",
            "NA",
        ]
    ] = None
    remarks: Optional[str] = None


class DMPActivityOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    project_code: Optional[str] = None
    project_name: Optional[str] = None
    gate_id: uuid.UUID
    gate_number: int
    serial_no: int
    apqp_sno: Optional[str] = None
    activity_name: str
    department: str
    is_applicable: bool
    is_mandatory: bool
    owner: Optional[UserRefOut] = None
    depends_on_activity_id: Optional[uuid.UUID] = None
    depends_on_activity_name: Optional[str] = None
    plan_start_date: Optional[date] = None
    plan_end_date: Optional[date] = None
    actual_start_date: Optional[date] = None
    actual_end_date: Optional[date] = None
    progress_pct: int = 0
    is_blocker: bool = False
    blocker_reason: Optional[str] = None
    document_url: Optional[str] = None
    plan_weeks: List[WeekBucketOut] = Field(default_factory=list)
    actual_weeks: List[WeekBucketOut] = Field(default_factory=list)
    slip_days: Optional[int] = None
    is_delayed: bool = False
    status: str
    remarks: Optional[str] = None
    updated_at: datetime
    signoff_stage: str = "MAKER_DRAFT"  # MAKER_DRAFT | CHECKER_PENDING | APPROVER_PENDING | APPROVED
    maker_submitted_at: Optional[datetime] = None
    checker: Optional[UserRefOut] = None
    checker_verified_at: Optional[datetime] = None
    approver: Optional[UserRefOut] = None
    approver_approved_at: Optional[datetime] = None
    linked_checklists_count: int = 0


class DMPRevisionCreateRequest(BaseModel):
    revision_note: str = Field(..., min_length=2, max_length=255, examples=["Updated T0/T1 baseline per MSIL SOR Rev B"])
    revision_date: Optional[date] = None
    verified_by_id: Optional[uuid.UUID] = None
    approved_by_id: Optional[uuid.UUID] = None


class DMPRevisionOut(BaseModel):
    id: uuid.UUID
    revision_number: str
    revision_note: str
    revision_date: date
    prepared_by: UserRefOut
    verified_by: Optional[UserRefOut] = None
    approved_by: Optional[UserRefOut] = None
    created_at: datetime


class DMPGateSectionOut(BaseModel):
    gate_id: uuid.UUID
    gate_number: int
    gate_code: str
    gate_name: str
    status: str
    rag_indicator: str
    submitted_by: Optional[UserRefOut] = None
    submitted_for_approval_at: Optional[datetime] = None
    admin1_approved_by: Optional[UserRefOut] = None
    admin1_approved_at: Optional[datetime] = None
    admin2_approved_by: Optional[UserRefOut] = None
    admin2_approved_at: Optional[datetime] = None
    total_applicable: int
    completed_count: int
    delayed_count: int
    completion_percentage: float
    open_points: int = 0
    closed_points: int = 0
    overdue_points: int = 0
    activities: List[DMPActivityOut]


class ProjectDetailResponse(ProjectSummaryOut):
    gates: List[ProjectGateSummaryOut]
    milestones: List[MilestoneOut]
    latest_revision: Optional[DMPRevisionOut] = None


class ProjectDMPResponse(BaseModel):
    project_id: uuid.UUID
    project_code: str
    customer_name: str
    model_name: str
    customer_part_numbers: List[str]
    customer_product_names: List[str]
    minda_product_names: List[str]
    plant_location: str
    responsible_dsn: UserRefOut
    dmp_plan_status: str
    dmp_plan_submitted_by: Optional[UserRefOut] = None
    dmp_plan_submitted_at: Optional[datetime] = None
    dmp_plan_approved_by: Optional[UserRefOut] = None
    dmp_plan_approved_at: Optional[datetime] = None
    dmp_plan_approval_remarks: Optional[str] = None
    current_gate_number: int
    overall_progress_pct: float = 0.0
    latest_revision: Optional[DMPRevisionOut] = None
    revisions: List[DMPRevisionOut] = Field(default_factory=list)
    customer_milestones: List[MilestoneOut] = Field(default_factory=list)
    minda_milestones: List[MilestoneOut] = Field(default_factory=list)
    gate_sections: List[DMPGateSectionOut] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Concept 2: Global Activities & Tasks Hub Schemas
# ---------------------------------------------------------------------------


class GlobalActivitiesKPIsOut(BaseModel):
    total_activities: int
    completed_count: int
    completed_pct: float
    in_progress_count: int
    in_progress_pct: float
    pending_count: int
    pending_pct: float
    overdue_count: int
    overdue_pct: float
    blockers_count: int
    blockers_pct: float


class PaginatedActivitiesResponse(BaseModel):
    kpis: GlobalActivitiesKPIsOut
    items: List[DMPActivityOut]
    total: int
    page: int
    page_size: int
    total_pages: int

class DMPActivitySignoffRequest(BaseModel):
    action: Literal[
        "MAKER_SUBMIT",
        "CHECKER_VERIFY",
        "APPROVER_APPROVE",
        "REJECT_TO_MAKER",
    ]
    remarks: Optional[str] = Field(default=None, max_length=1000)