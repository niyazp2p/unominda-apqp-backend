import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


EmploymentType = Literal["PERMANENT", "CONTRACT", "PROBATION", "INTERN"]
LeaveType = Literal["CASUAL", "SICK", "EARNED", "COMP_OFF"]
LeaveDecision = Literal["APPROVED", "REJECTED"]
EmployeeDocType = Literal[
    "OFFER_LETTER", "ID_PROOF", "QUALIFICATION", "NDA", "APPRAISAL", "OTHER"
]


class WorkShiftOut(BaseModel):
    id: uuid.UUID
    name: str
    start_time: str
    end_time: str
    plant_location: str
    is_active: bool

    model_config = {"from_attributes": True}


class WorkShiftCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    plant_location: str = Field(default="ALL", min_length=2, max_length=50)


class EmployeeProfilePatchRequest(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    designation: Optional[str] = Field(default=None, max_length=120)
    department: Optional[str] = Field(default=None, max_length=100)
    phone_number: Optional[str] = Field(default=None, max_length=30)
    emergency_contact_name: Optional[str] = Field(default=None, max_length=120)
    emergency_contact_phone: Optional[str] = Field(default=None, max_length=30)
    joining_date: Optional[date] = None
    employment_type: Optional[EmploymentType] = None
    work_location: Optional[str] = Field(default=None, max_length=120)
    plant_location: Optional[str] = Field(default=None, min_length=2, max_length=50)
    shift_id: Optional[uuid.UUID] = None
    upline_manager_id: Optional[uuid.UUID] = None


class EmployeeListItemOut(BaseModel):
    id: uuid.UUID
    employee_id: str
    email: str
    full_name: str
    designation: Optional[str] = None
    department: Optional[str] = None
    plant_location: str
    work_location: Optional[str] = None
    employment_type: str
    is_active: bool
    role_name: str
    active_tasks_count: int = 0
    overdue_tasks_count: int = 0


class PaginatedEmployeesResponse(BaseModel):
    items: List[EmployeeListItemOut]
    total: int
    page: int
    page_size: int
    total_pages: int


# ---------------------------------------------------------------------------
# Selected Employee Workspace (Hero Card + 6 Nested Sub-Tabs)
# ---------------------------------------------------------------------------


class WorkloadBreakdownOut(BaseModel):
    workload_pct: int  # e.g. 72
    total_activities: int
    in_progress_count: int
    completed_count: int
    pending_count: int
    overdue_count: int


class EmployeeProjectAllocationOut(BaseModel):
    project_id: uuid.UUID
    project_code: str
    customer_name: str
    model_name: str
    plant_location: str
    current_gate_number: int
    project_grade: str
    role_in_project: str  # "DMP Owner" | "CFT Member (DESIGN)" | "Task Assignee"
    allocation_pct: int  # e.g. 40, 20, 60, 85


class AssignedWorkItemOut(BaseModel):
    id: uuid.UUID
    source_type: Literal["DMP_ACTIVITY", "OBSERVATION_TICKET", "REQUIREMENT_REVIEW"]
    title: str
    project_id: uuid.UUID
    project_code: str
    gate_label: str  # e.g. "PRJ-0251 (G-1)"
    due_date: Optional[date] = None
    status: str  # "In Progress" | "Pending" | "Completed" | "Overdue"


class EmployeeWorkHistoryItemOut(BaseModel):
    id: str
    event_date: str  # ISO date/timestamp
    activity_title: str
    remarks: str
    source: str


class EmployeeWorkspaceResponse(BaseModel):
    # Hero Profile Card
    id: uuid.UUID
    employee_id: str
    email: str
    full_name: str
    designation: Optional[str] = None
    department: Optional[str] = None
    phone_number: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    plant_location: str
    work_location: Optional[str] = None
    joining_date: Optional[date] = None
    experience_years: Optional[float] = None
    employment_type: str
    is_active: bool
    role_id: uuid.UUID
    role_name: str
    upline_manager_id: Optional[uuid.UUID] = None
    upline_manager_name: Optional[str] = None
    shift: Optional[WorkShiftOut] = None
    teams: List[Dict[str, Any]] = Field(default_factory=list)

    # Overview Widgets
    workload: WorkloadBreakdownOut
    active_projects_count: int
    project_allocations: List[EmployeeProjectAllocationOut]
    recent_assigned_activities: List[AssignedWorkItemOut]
    work_history: List[EmployeeWorkHistoryItemOut]


# ---------------------------------------------------------------------------
# Leave Management, Documents & Performance Reviews
# ---------------------------------------------------------------------------


class LeaveRequestCreate(BaseModel):
    leave_type: LeaveType
    start_date: date
    end_date: date
    days_count: Decimal = Field(..., gt=0, le=60)
    reason: str = Field(..., min_length=3, max_length=1000)


class LeaveDecisionRequest(BaseModel):
    decision: LeaveDecision
    reviewer_remarks: Optional[str] = Field(default=None, max_length=500)


class LeaveRequestOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    employee_name: str
    employee_code: str
    leave_type: str
    start_date: date
    end_date: date
    days_count: Decimal
    reason: str
    status: str
    approved_by_name: Optional[str] = None
    reviewer_remarks: Optional[str] = None
    decided_at: Optional[datetime] = None
    created_at: datetime


class EmployeeDocumentCreate(BaseModel):
    doc_type: EmployeeDocType
    title: str = Field(..., min_length=2, max_length=200)
    file_url: str = Field(..., min_length=5, max_length=2000)


class EmployeeDocumentOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    doc_type: str
    title: str
    file_url: str
    uploaded_by_name: str
    uploaded_at: datetime


class PerformanceReviewCreate(BaseModel):
    user_id: uuid.UUID
    review_cycle: str = Field(..., min_length=3, max_length=50)
    goals_json: List[Dict[str, Any]] = Field(default_factory=list)


class SelfAssessmentSubmitRequest(BaseModel):
    self_assessment: str = Field(..., min_length=5, max_length=4000)


class ManagerReviewSubmitRequest(BaseModel):
    manager_feedback: str = Field(..., min_length=5, max_length=4000)
    rating: Decimal = Field(..., ge=1, le=5)


class PerformanceReviewOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    employee_name: str
    review_cycle: str
    goals_json: List[Dict[str, Any]]
    self_assessment: Optional[str] = None
    manager_feedback: Optional[str] = None
    rating: Optional[Decimal] = None
    reviewed_by_name: Optional[str] = None
    status: str
    created_at: datetime
    updated_at: datetime