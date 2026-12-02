import uuid
from datetime import date
from typing import List, Optional
from pydantic import BaseModel, Field


class ImportedMilestonePreview(BaseModel):
    track: str
    milestone_code: str
    milestone_label: str
    plan_date: Optional[date] = None
    actual_date: Optional[date] = None
    status: str


class ImportedActivityPreview(BaseModel):
    gate_number: int
    serial_no: int
    apqp_sno: Optional[str] = None
    activity_name: str
    is_applicable: bool
    plan_start_date: Optional[date] = None
    plan_end_date: Optional[date] = None
    actual_start_date: Optional[date] = None
    actual_end_date: Optional[date] = None
    status: str
    remarks: Optional[str] = None
    matched_template: bool


class DMPExcelImportResponse(BaseModel):
    dry_run: bool
    message: str
    project_id: Optional[uuid.UUID] = None
    project_code: Optional[str] = None
    customer_name: str
    model_name: str
    development_type: str
    plant_location: str
    category: str
    extracted_part_numbers: List[str] = Field(default_factory=list)
    extracted_customer_products: List[str] = Field(default_factory=list)
    extracted_minda_products: List[str] = Field(default_factory=list)
    extracted_revision_number: str = "01"
    extracted_revision_note: str = "Imported from Legacy DMP"
    extracted_revision_date: Optional[date] = None
    milestones_matched: int
    activities_parsed: int
    activities_matched_to_template: int
    custom_activities_added: int
    warnings: List[str] = Field(default_factory=list)
    milestones_preview: List[ImportedMilestonePreview] = Field(default_factory=list)
    activities_preview: List[ImportedActivityPreview] = Field(default_factory=list)