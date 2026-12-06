import uuid
from datetime import date, datetime
from typing import List, Literal, Optional
from pydantic import BaseModel, Field, model_validator

from app.schemas.apqp import UserRefOut

LabLocation = Literal[
    "CENTRAL_LAB", "BWL_LAB", "GUJ_LAB", "SUK_LAB", "EXTERNAL_NABL"
]
LabTestCategory = Literal[
    "DVP_VALIDATION",
    "MATERIAL",
    "ENVIRONMENTAL",
    "DIMENSIONAL_CMM",
    "RELIABILITY",
    "PV_VALIDATION",
]
LabTestStatus = Literal[
    "PLANNED",
    "IN_PROCESS",
    "COMPLETED_ON_TIME",
    "COMPLETED_WITH_DELAY",
    "OVERDUE",
]
LabResultVerdict = Literal["PENDING", "PASS", "FAIL", "CONDITIONAL_PASS"]


# ---------------------------------------------------------------------------
# Lab Microplan & Test Order Requests
# ---------------------------------------------------------------------------


class LabMicroplanCreateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    lab_location: LabLocation = "CENTRAL_LAB"
    auto_sync_from_dmp: bool = Field(
        default=True,
        description="Automatically imports DVP&R, UPPT, and HVPT activities from the project DMP with target timelines",
    )
    remarks: Optional[str] = Field(default=None, max_length=1000)


class LabTestOrderCreateRequest(BaseModel):
    test_name: str = Field(..., min_length=2, max_length=255)
    test_category: LabTestCategory = "DVP_VALIDATION"
    test_standard: Optional[str] = Field(default=None, max_length=120)
    part_number_ref: Optional[str] = Field(default=None, max_length=100)
    sample_qty: int = Field(default=3, ge=1, le=500)
    linked_dmp_activity_id: Optional[uuid.UUID] = Field(
        default=None,
        description="Optional DMP activity whose plan_end_date defines the test deadline window",
    )
    plan_start_date: Optional[date] = None
    plan_end_date: Optional[date] = None
    assigned_lab_engineer_id: Optional[uuid.UUID] = None
    remarks: Optional[str] = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_dates(self) -> "LabTestOrderCreateRequest":
        if (
            self.plan_start_date
            and self.plan_end_date
            and self.plan_end_date < self.plan_start_date
        ):
            raise ValueError("plan_end_date cannot be earlier than plan_start_date.")
        return self


class LabTestOrderUpdateRequest(BaseModel):
    test_name: Optional[str] = Field(default=None, min_length=2, max_length=255)
    test_category: Optional[LabTestCategory] = None
    test_standard: Optional[str] = Field(default=None, max_length=120)
    part_number_ref: Optional[str] = Field(default=None, max_length=100)
    sample_qty: Optional[int] = Field(default=None, ge=1, le=500)
    plan_start_date: Optional[date] = None
    plan_end_date: Optional[date] = None
    actual_start_date: Optional[date] = None
    actual_end_date: Optional[date] = None
    status: Optional[LabTestStatus] = None
    result_verdict: Optional[LabResultVerdict] = None
    assigned_lab_engineer_id: Optional[uuid.UUID] = None
    report_url: Optional[str] = Field(default=None, max_length=500)
    remarks: Optional[str] = Field(default=None, max_length=1000)


# ---------------------------------------------------------------------------
# Lab Microplan & Test Order Responses
# ---------------------------------------------------------------------------


class LabTestOrderOut(BaseModel):
    id: uuid.UUID
    microplan_id: uuid.UUID
    project_id: uuid.UUID
    project_code: str
    customer_name: str
    model_name: str
    plant_location: str
    linked_dmp_activity_id: Optional[uuid.UUID] = None
    linked_dmp_activity_name: Optional[str] = None
    test_code: str
    test_name: str
    test_category: str
    test_standard: Optional[str] = None
    part_number_ref: Optional[str] = None
    sample_qty: int
    dmp_window_end_date: Optional[date] = None
    plan_start_date: Optional[date] = None
    plan_end_date: Optional[date] = None
    actual_start_date: Optional[date] = None
    actual_end_date: Optional[date] = None
    slip_days: Optional[int] = None
    status: str
    result_verdict: str
    is_delayed_vs_dmp: bool
    assigned_lab_engineer: Optional[UserRefOut] = None
    verified_by: Optional[UserRefOut] = None
    report_url: Optional[str] = None
    remarks: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class LabMicroplanDetailResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    project_code: str
    customer_name: str
    model_name: str
    plant_location: str
    microplan_code: str
    title: str
    lab_location: str
    status: str
    prepared_by: UserRefOut
    approved_by: Optional[UserRefOut] = None
    approved_at: Optional[datetime] = None
    remarks: Optional[str] = None
    metrics: "LabMetricsBucketOut"
    test_orders: List[LabTestOrderOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Lab Monitoring Dashboard Schemas (Overall, Project-wise, Customer-wise)
# ---------------------------------------------------------------------------


class LabMetricsBucketOut(BaseModel):
    planned_test: int
    completed_on_time: int
    in_process: int
    complete_with_delay: int
    overdue: int
    total_tests: int
    on_time_rate_pct: float


class LabProjectWiseRowOut(LabMetricsBucketOut):
    project_id: uuid.UUID
    project_code: str
    customer_name: str
    model_name: str
    plant_location: str
    microplan_code: Optional[str] = None


class LabCustomerWiseRowOut(LabMetricsBucketOut):
    customer_name: str
    project_count: int


class LabMonitoringDashboardResponse(BaseModel):
    plant_scope: str
    generated_at: datetime
    cached: bool = False
    total_overall: LabMetricsBucketOut
    project_wise: List[LabProjectWiseRowOut] = Field(default_factory=list)
    customer_wise: List[LabCustomerWiseRowOut] = Field(default_factory=list)