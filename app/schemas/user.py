import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator


class UplineManagerSummary(BaseModel):
    id: uuid.UUID
    employee_id: str
    full_name: str
    email: str

    model_config = {"from_attributes": True}


class UserTeamSummary(BaseModel):
    team_id: uuid.UUID
    team_name: str
    plant_location: str
    discipline: str


class UserProfileResponse(BaseModel):
    id: uuid.UUID
    employee_id: str
    email: str
    full_name: str
    plant_location: str
    department: Optional[str] = None
    avatar_url: Optional[str] = None
    timezone: str
    preferences: Dict[str, Any] = Field(default_factory=dict)
    role: str
    permissions: List[str]
    upline_manager: Optional[UplineManagerSummary] = None
    teams: List[UserTeamSummary] = Field(default_factory=list)
    must_change_password: bool
    created_at: datetime


class UserProfileUpdateRequest(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    avatar_url: Optional[str] = Field(default=None, max_length=500)
    timezone: Optional[str] = Field(default=None, max_length=50)
    preferences: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Key-value UI preferences (merged with existing preferences)",
    )


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=6, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def validate_password_strength(cls, value: str) -> str:
        if not any(ch.isalpha() for ch in value) or not any(ch.isdigit() for ch in value):
            raise ValueError(
                "New password must contain at least one letter and one number."
            )
        return value


class UserSessionResponse(BaseModel):
    id: uuid.UUID
    device_name: Optional[str] = None
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    is_current: bool
    last_active_at: datetime
    created_at: datetime
    expires_at: datetime


class AccountAnonymizeRequest(BaseModel):
    confirm_password: str = Field(
        ...,
        min_length=6,
        max_length=128,
        description="Current password required to confirm permanent account anonymization",
    )


class UserActionResponse(BaseModel):
    message: str
    detail: Optional[str] = None