import uuid
from typing import List, Optional
from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    identifier: str = Field(
        ...,
        min_length=2,
        max_length=255,
        description="Employee ID (e.g., UM1042) or official corporate email",
    )
    password: str = Field(..., min_length=6, max_length=128)
    device_name: Optional[str] = Field(
        default=None,
        max_length=150,
        description="Optional client device label (e.g., 'Chrome on Windows - BWL Plant')",
    )


class AuthUserSummary(BaseModel):
    id: uuid.UUID
    employee_id: str
    email: str
    full_name: str
    role: str
    plant_location: str
    permissions: List[str]

    model_config = {"from_attributes": True}


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(default=900, description="Access token TTL in seconds")
    must_change_password: bool = Field(
        default=False,
        description="If true, frontend must route user to PUT /api/v1/users/me/password",
    )
    user: AuthUserSummary


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(..., min_length=10)


class ForgotPasswordRequest(BaseModel):
    identifier: str = Field(
        ...,
        min_length=2,
        max_length=255,
        description="Employee ID or corporate email of the locked-out user",
    )
    reason: Optional[str] = Field(
        default=None,
        max_length=300,
        description="Optional note for the upline manager/admin",
    )


class AuthMessageResponse(BaseModel):
    message: str
    detail: Optional[str] = None