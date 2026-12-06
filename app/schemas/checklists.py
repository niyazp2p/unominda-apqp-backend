import uuid
from datetime import date, datetime
from typing import List, Literal, Optional
from pydantic import BaseModel, Field

from app.schemas.apqp import UserRefOut


# ---------------------------------------------------------------------------
# SOP Template Schemas
# ---------------------------------------------------------------------------


class ChecklistTemplateItemCreateRequest(BaseModel):
    item_code: str = Field(..., min_length=1, max_length=20)
    question_text: str = Field(..., min_length=3, max_length=2000)
    is_mandatory: bool = Field(default=True)


class ChecklistTemplateCreateRequest(BaseModel):
    sop_code: str = Field(..., min_length=3, max_length=60, examples=["SOP_0703_F66"])
    title: str = Field(..., min_length=3, max_length=200)
    gate_number: int = Field(..., ge=1, le=4)
    checkpoint_key: str = Field(..., min_length=3, max_length=60)
    items: List[ChecklistTemplateItemCreateRequest] = Field(default_factory=list)


class ChecklistTemplateItemOut(BaseModel):
    id: uuid.UUID
    item_code: str
    sort_order: int
    question_text: str
    is_mandatory: bool

    model_config = {"from_attributes": True}


class ChecklistTemplateOut(BaseModel):
    id: uuid.UUID
    sop_code: str
    title: str
    gate_number: int
    checkpoint_key: str
    is_active: bool
    items: List[ChecklistTemplateItemOut] = Field(default_factory=list)

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Observation Ticket Schemas
# ---------------------------------------------------------------------------


class ObservationBriefOut(BaseModel):
    id: uuid.UUID
    ticket_number: str
    status: str
    issue_description: str
    target_date: date
    assigned_to: UserRefOut
    evidence_url: Optional[str] = None


class ObservationCreateRequest(BaseModel):
    response_id: uuid.UUID = Field(
        ...,
        description="Target ChecklistResponse row UUID that failed review",
    )
    issue_description: str = Field(..., min_length=3, max_length=2000)
    action_plan: Optional[str] = Field(default=None, max_length=2000)
    assigned_to_id: uuid.UUID = Field(
        ...,
        description="Engineer or CFT owner responsible for closing the observation",
    )
    target_date: date = Field(
        ...,
        description="Target closure date (automatically flips to OVERDUE if breached)",
    )


class ObservationSubmitFixRequest(BaseModel):
    action_plan: str = Field(..., min_length=3, max_length=2000)
    closure_remarks: Optional[str] = Field(default=None, max_length=2000)
    evidence_url: Optional[str] = Field(
        default=None,
        max_length=500,
        description="URL to CAD screenshot, CMM report, Moldflow study, or PPAP proof",
    )


class ObservationVerifyCloseRequest(BaseModel):
    closure_remarks: Optional[str] = Field(default=None, max_length=2000)
    mom_notes: Optional[str] = Field(
        default=None,
        max_length=2000,
        description="Optional update to the parent checksheet question's MOM column",
    )


class ObservationOut(BaseModel):
    id: uuid.UUID
    ticket_number: str
    project_id: uuid.UUID
    project_code: str
    customer_name: str
    model_name: str
    plant_location: str
    gate_id: uuid.UUID
    gate_number: int
    checklist_id: uuid.UUID
    sop_code: str
    response_id: uuid.UUID
    item_code: str
    question_text: str
    issue_description: str
    action_plan: Optional[str] = None
    assigned_to: UserRefOut
    raised_by: UserRefOut
    target_date: date
    is_overdue: bool
    status: str
    evidence_url: Optional[str] = None
    closure_remarks: Optional[str] = None
    verified_by: Optional[UserRefOut] = None
    closed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class PaginatedObservationsResponse(BaseModel):
    items: List[ObservationOut]
    total: int
    page: int
    page_size: int
    total_pages: int


# ---------------------------------------------------------------------------
# Project Checksheet & Line-Item Response Schemas
# ---------------------------------------------------------------------------


class ChecklistResponseUpdateRequest(BaseModel):
    status: Literal["CLOSED", "OPEN", "NA"]
    mom_notes: Optional[str] = Field(
        default=None,
        max_length=2000,
        description="Minutes of Meeting (MOM) notes recorded during NPC review",
    )
    issue_description: Optional[str] = Field(default=None, max_length=2000)
    action_plan: Optional[str] = Field(default=None, max_length=2000)
    assigned_to_id: Optional[uuid.UUID] = None
    target_date: Optional[date] = None


class ChecklistResponseOut(BaseModel):
    id: uuid.UUID
    checklist_id: uuid.UUID
    item_code: str
    sort_order: int
    question_text: str
    status: str
    mom_notes: Optional[str] = None
    reviewed_by: Optional[UserRefOut] = None
    observations: List[ObservationBriefOut] = Field(default_factory=list)
    updated_at: datetime


class ProjectChecklistHeaderUpdateRequest(BaseModel):
    part_number_ref: Optional[str] = Field(default=None, max_length=100)
    rev_no: Optional[str] = Field(default=None, max_length=20)
    review_date: Optional[date] = None
    linked_dmp_activity_id: Optional[uuid.UUID] = None
    status: Optional[
        Literal["ON_TIME", "IN_PROGRESS", "DELAYED", "POSTPONED", "CLOSED_WITH_DELAY", "NA"]
    ] = None


class ProjectChecklistSummaryOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    project_code: Optional[str] = None
    project_name: Optional[str] = None
    gate_id: uuid.UUID
    gate_number: int
    sop_code: str
    title: str
    checkpoint_key: str
    part_number_ref: Optional[str] = None
    rev_no: str
    review_date: Optional[date] = None
    status: str
    prepared_by: Optional[UserRefOut] = None
    verified_by: Optional[UserRefOut] = None
    verified_at: Optional[datetime] = None
    approved_by: Optional[UserRefOut] = None
    approved_at: Optional[datetime] = None
    total_items: int
    closed_count: int
    open_count: int
    overdue_count: int
    na_count: int
    created_at: datetime
    linked_dmp_activity_id: Optional[uuid.UUID] = None
    is_delayed_vs_dmp: bool = False


class ProjectChecklistDetailResponse(ProjectChecklistSummaryOut):
    responses: List[ChecklistResponseOut] = Field(default_factory=list)


class GlobalChecklistsKPIsOut(BaseModel):
    total_templates: int
    assigned_checklists: int
    completed_checklists: int
    open_items: int
    overdue_items: int
    na_items: int


class GlobalChecklistsResponse(BaseModel):
    kpis: GlobalChecklistsKPIsOut
    items: List[ProjectChecklistSummaryOut]