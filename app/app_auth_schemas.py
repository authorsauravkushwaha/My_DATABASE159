"""Public contracts for project application identity; no stored secrets in output."""

import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.schemas import RecordResponse


class EmailInput(BaseModel):
    email: EmailStr
    model_config = ConfigDict(extra="forbid")


class AppLogin(EmailInput):
    password: str = Field(min_length=1, max_length=128)


class OtpRequest(EmailInput):
    purpose: Literal["signup", "password_reset"] = "signup"


class OtpReceipt(BaseModel):
    challenge_id: str
    expires_in: int = 600
    message: str = "If eligible, a verification code has been sent."


class ProfileInput(BaseModel):
    profile: dict[str, Any] = Field(default_factory=dict, max_length=64)
    model_config = ConfigDict(extra="forbid")

    @field_validator("profile")
    @classmethod
    def bounded_profile(cls, value):
        try:
            size = len(json.dumps(value, allow_nan=False, ensure_ascii=False).encode())
        except (ValueError, TypeError, RecursionError):
            raise ValueError("Profile must contain valid JSON")
        if size > 16_384:
            raise ValueError("Profile exceeds 16 KiB")
        return value


class OtpVerify(ProfileInput):
    challenge_id: str = Field(min_length=36, max_length=36)
    code: str = Field(pattern=r"^[0-9]{6}$")
    password: str | None = Field(default=None, min_length=12, max_length=128)


class AppUserResponse(BaseModel):
    id: str
    project_id: str
    email: str
    profile: dict[str, Any]
    email_verified_at: datetime | None
    disabled_at: datetime | None
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class AppSession(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 900
    user: AppUserResponse


class AppAuthSettingsUpdate(BaseModel):
    enabled: bool
    enabled_collections: list[str] = Field(default_factory=list, max_length=1000)
    model_config = ConfigDict(extra="forbid")


class AppAuthSettings(BaseModel):
    enabled: bool
    enabled_collections: list[str]
    total_users: int
    verified_users: int
    disabled_users: int
    owned_records: int
    delivery: Literal["smtp", "development_file", "unconfigured"]
    otp_ttl_seconds: int = 600
    otp_max_attempts: int = 5
    resend_cooldown_seconds: int = 60


class AppUserPage(BaseModel):
    users: list[AppUserResponse]
    next_cursor: str | None


class AppUserStateUpdate(BaseModel):
    disabled: bool
    model_config = ConfigDict(extra="forbid")


class OwnedRecordPage(BaseModel):
    records: list["RecordResponse"]
    next_cursor: str | None
