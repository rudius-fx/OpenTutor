"""Auth request/response schemas."""

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

MAX_EMAIL_LENGTH = 255

# Deliberately lenient: one @, no whitespace, a dot in the domain. Anything
# stricter rejects addresses that work in practice, and the real proof of a
# valid identifier here is whether the account can be created with it.
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalise_email(value: str) -> str:
    """Strip and lowercase, so ``Me@Example.com`` and ``me@example.com`` are one account.

    Applied on the way in (both on register and on login) rather than at the
    storage layer, because that is the only place both paths share.
    """
    email = value.strip().lower()
    if len(email) > MAX_EMAIL_LENGTH:
        raise ValueError(f"Email must be at most {MAX_EMAIL_LENGTH} characters")
    if not _EMAIL_PATTERN.match(email):
        raise ValueError("Enter a valid email address")
    return email


# `EmailStr` would need the optional `email-validator` package, which this
# install does not ship; this keeps the check and the dependency list honest.
NormalisedEmail = Annotated[str, AfterValidator(normalise_email)]


class RegisterRequest(BaseModel):
    email: NormalisedEmail = Field(..., max_length=MAX_EMAIL_LENGTH)
    password: str = Field(..., min_length=8, max_length=128)
    name: str = Field(default="User", max_length=100)
    invite_code: str | None = Field(default=None, max_length=64)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    # No length floor on the password: a wrong password must be a 401, not a 422.
    email: NormalisedEmail = Field(..., max_length=MAX_EMAIL_LENGTH)
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    id: str
    email: str | None
    name: str
    role: Literal["admin", "user", "guest"] = "user"
    is_active: bool = True
    allow_shared_ai: bool = False
    has_personal_llm: bool = False
    has_personal_mineru: bool = False
    ai_available: bool = True

    model_config = {"from_attributes": True}


class AuthStatusResponse(BaseModel):
    """What the login page needs to decide which form to show.

    Deliberately unauthenticated and free of account details: it answers
    "is auth on?", "is there an owner yet?" and "is there a passwordless user
    waiting to be claimed?", nothing about who.
    """

    auth_enabled: bool
    #: At least one user has a password, so the owner account exists.
    has_accounts: bool
    #: Exactly one passwordless user exists and no owner yet — the first
    #: registration should adopt that row instead of creating a new one.
    needs_bootstrap: bool
    #: Whether the administrator has enabled passwordless guest login.
    guest_enabled: bool = False
    #: Current global registration policy after initial bootstrap.
    registration_mode: Literal["closed", "invite_only", "open"] = "invite_only"


class GuestSettingsResponse(BaseModel):
    enabled: bool


class GuestSettingsUpdateRequest(BaseModel):
    enabled: bool


class DevicePairingCreateResponse(BaseModel):
    code: str
    expires_at: str
    expires_in_seconds: int


class DevicePairingExchangeRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=32)
    device_name: str = Field(default="Device", min_length=1, max_length=100)


class DevicePairingExchangeResponse(BaseModel):
    token: str
    token_id: str
    name: str
    token_prefix: str
    created_at: str


class DeviceTokenItem(BaseModel):
    id: str
    name: str
    token_prefix: str
    created_at: str
    last_used_at: str | None = None
    revoked_at: str | None = None
