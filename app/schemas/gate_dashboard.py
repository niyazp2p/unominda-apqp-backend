import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from app.schemas.apqp import UserRefOut


# ---------------------------------------------------------------------------
# Gatekeeper & Digital Sign-Off Schemas
# ---------------------------------------------------------------------------


class GateBlockingReasonOut(BaseModel):
    rule: str = Field(
        ...,
        examples=["DMP_INCOMPLETE", "OPEN_OBSERVATIONS", "PREVIOUS_GATE_LOCKED", "MISSING_ADMIN1_SIGNOFF"],
    )
    message: str
    reference_id: Optional[str] = None
    reference_code: Optional[str] = None


class GateReadinessResponse(BaseModel):
    project_id: uuid.UUID
    project_code: str
    gate_id: uuid.UUID
    gate_number: int
    gate_code: str
    gate_name: str
    status: str
    rag_indicator: str

    # Rule 1: Sequential Gate Check
    previous_gate_completed: bool

    # Rule 2: 100% DMP Completion Check
    total_applicable_activities: int
    completed_activities: int
    dmp_completion_percentage: float
    dmp_ready: bool

    # Rule 3: Zero Open / Overdue Checksheet & Observation Check
    open_checklist_items: int
    overdue_checklist_items: int
    open_observations_count: int
    overdue_observations_count: int
    checklists_ready: bool

    # Rule 4: Dual Admin Digital Sign-Offs
    admin1_signed: bool
    admin1_approved_by: Optional[UserRefOut] = None
    admin1_approved_at: Optional[datetime] = None
    admin1_remarks: Optional[str] = None

    admin2_signed: bool
    admin2_approved_by: Optional[UserRefOut] = None
    admin2_approved_at: Optional[datetime] = None
    admin2_remarks: Optional[str] = None

    # Overall Gate Transition Verdict
    ready_for_admin1: bool
    ready_for_admin2: bool
    can_unlock_next_gate: bool
    blocking_reasons: List[GateBlockingReasonOut] = Field(default_factory=list)


class GateApproveRequest(BaseModel):
    remarks: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="Official sign-off notes recorded in the gate audit log",
    )


class GateRevokeApprovalRequest(BaseModel):
    target_role: str = Field(
        default="ALL",
        description="Specify 'ADMIN_1', 'ADMIN_2', or 'ALL' to revoke pending signatures prior to gate lock",
    )
    reason: str = Field(..., min_length=3, max_length=500)


class GateTransitionLogOut(BaseModel):
    id: uuid.UUID
    gate_number: int
    gate_name: str
    action: str
    actor: Optional[UserRefOut] = None
    blocking_reasons: List[Dict[str, Any]] = Field(default_factory=list)
    ip_address: Optional[str] = None
    created_at: datetime


class GateApprovalActionResponse(BaseModel):
    message: str
    gate_number: int
    gate_name: str
    new_gate_status: str
    next_gate_unlocked: Optional[int] = None
    project_current_gate: int
    readiness: GateReadinessResponse


# ---------------------------------------------------------------------------
# Master Matrix Dashboard Schemas
# ---------------------------------------------------------------------------


class CheckpointMatrixCellOut(BaseModel):
    """Represents one checkpoint column block on the Uno Minda Master Matrix."""
    checkpoint_key: str
    sop_code: str
    title: str
    gate_number: int
    status: str  # ON_TIME | IN_PROGRESS | DELAYED | POSTPONED | CLOSED_WITH_DELAY | NA
    open_points: int
    closed_points: int
    overdue_points: int


class MasterMatrixRowOut(BaseModel):
    """One project row in the Master Matrix Dashboard."""
    serial_no: int
    project_id: uuid.UUID
    project_code: str
    development_type: str  # FMS | BTP
    customer_name: str
    model_name: str
    customer_part_numbers: List[str]
    umkl_code: Optional[str] = None
    mds_release_status: str
    mds_release_date: Optional[date] = None
    microplan_release_date: Optional[date] = None
    responsible_dsn_name: str
    minda_product_names: List[str]
    plant_location: str
    current_gate_number: int
    current_gate_label: str  # e.g., "Gate-2"
    category: str

    # Checkpoint Columns (Customer Input Req -> Final PPAP Release)
    checkpoints: List[CheckpointMatrixCellOut] = Field(default_factory=list)

    # Gate Statuses (G1..G4)
    gate_statuses: Dict[str, str] = Field(default_factory=dict)

    # Right-hand Matrix Summary Counters & Score
    on_time_count: int
    in_progress_count: int
    delayed_count: int
    postponed_count: int
    closed_with_delay_count: int
    total_open_points: int
    total_closed_points: int
    total_overdue_points: int
    total_points: int
    project_rating: Decimal
    project_grade: str  # A | B | C | D
    rag_status: str  # GREEN | YELLOW | RED


class MasterMatrixKPIsOut(BaseModel):
    total_projects: int
    rag_complete_green: int
    rag_in_progress_yellow: int
    rag_open_issue_red: int
    grade_a_count: int
    grade_b_count: int
    grade_c_count: int
    grade_d_count: int
    total_open_observations: int
    total_overdue_observations: int
    average_project_rating: Decimal


class MasterMatrixResponse(BaseModel):
    plant_scope: str
    generated_at: datetime
    cached: bool = False
    kpis: MasterMatrixKPIsOut
    rows: List[MasterMatrixRowOut] = Field(default_factory=list)