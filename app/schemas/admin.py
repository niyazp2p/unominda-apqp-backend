import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, EmailStr, Field


class PermissionOut(BaseModel):
    id: uuid.UUID
    code: str
    module: str
    description: Optional[str] = None

    model_config = {"from_attributes": True}


class RoleOut(BaseModel):
    id: uuid.UUID
    name: str
    description: Optional[str] = None
    is_system_role: bool
    permissions: List[PermissionOut] = Field(default_factory=list)
    created_at: datetime

    model_config = {"from_attributes": True}


class CreateRoleRequest(BaseModel):
    name: str = Field(
        ...,
        min_length=2,
        max_length=64,
        description="Unique role identifier (automatically normalized to UPPER_SNAKE_CASE)",
    )
    description: Optional[str] = Field(default=None, max_length=255)
    permission_codes: List[str] = Field(
        ...,
        min_length=1,
        description="List of valid permission codes (e.g., ['users:read', 'dmp:write'])",
    )


class AdminUserCreateRequest(BaseModel):
    employee_id: str = Field(..., min_length=2, max_length=50)
    email: EmailStr
    full_name: str = Field(..., min_length=2, max_length=150)
    temporary_password: str = Field(..., min_length=8, max_length=128)
    plant_location: str = Field(default="BWL", min_length=2, max_length=50)
    department: Optional[str] = Field(default=None, max_length=100)
    role_id: uuid.UUID
    upline_manager_id: Optional[uuid.UUID] = None


class AdminUserStatusUpdateRequest(BaseModel):
    is_active: bool = Field(
        ...,
        description="True to activate/unsuspend; False to immediately suspend and revoke all sessions",
    )
    reason: Optional[str] = Field(default=None, max_length=255)


class AdminUserRoleAssignRequest(BaseModel):
    role_id: uuid.UUID = Field(
        ...,
        description="Target Role UUID to assign (or fallback viewer/engineer role when revoking admin rights)",
    )
    reason: Optional[str] = Field(default=None, max_length=255)


class AdminHierarchyUpdateRequest(BaseModel):
    upline_manager_id: Optional[uuid.UUID] = Field(
        default=None,
        description="New reporting manager UUID (set null to detach upline)",
    )
    plant_location: Optional[str] = Field(default=None, min_length=2, max_length=50)
    department: Optional[str] = Field(default=None, max_length=100)


class AdminResetPasswordRequest(BaseModel):
    temporary_password: str = Field(..., min_length=8, max_length=128)
    force_change_on_login: bool = Field(default=True)


class AuditLogEntryOut(BaseModel):
    id: uuid.UUID
    action: str
    actor_name: Optional[str] = None
    actor_employee_id: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)
    ip_address: Optional[str] = None
    created_at: datetime


class AdminUserSummaryOut(BaseModel):
    id: uuid.UUID
    employee_id: str
    email: str
    full_name: str
    plant_location: str
    department: Optional[str] = None
    role_id: uuid.UUID
    role_name: str
    upline_manager_id: Optional[uuid.UUID] = None
    upline_manager_name: Optional[str] = None
    is_active: bool
    is_deleted: bool
    reset_requested: bool
    reset_requested_at: Optional[datetime] = None
    must_change_password: bool
    created_at: datetime


class PaginatedUsersResponse(BaseModel):
    items: List[AdminUserSummaryOut]
    total: int
    page: int
    page_size: int
    total_pages: int


class AdminUserDetailResponse(AdminUserSummaryOut):
    timezone: str
    permissions: List[str] = Field(default_factory=list)
    subordinates_count: int = 0
    active_sessions_count: int = 0
    teams: List[Dict[str, Any]] = Field(default_factory=list)
    audit_logs: List[AuditLogEntryOut] = Field(default_factory=list)


class TeamCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    plant_location: str = Field(..., min_length=2, max_length=50)
    lead_user_id: Optional[uuid.UUID] = None
    description: Optional[str] = None


class TeamMemberAssignRequest(BaseModel):
    user_id: uuid.UUID
    discipline: str = Field(
        default="DESIGN",
        max_length=50,
        description="e.g., DESIGN, QUALITY, TOOLING, PURCHASE, MANUFACTURING",
    )


class TeamOut(BaseModel):
    id: uuid.UUID
    name: str
    plant_location: str
    lead_user_id: Optional[uuid.UUID] = None
    description: Optional[str] = None
    is_active: bool
    member_count: int = 0
    created_at: datetime