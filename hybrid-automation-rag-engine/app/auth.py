import hashlib
import json
import os
import secrets

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class Principal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    department: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    credential_id: str = Field(pattern=r"^[a-f0-9]{16}$")


def authenticate_api_key(api_key: str | None) -> Principal:
    raw_keys = os.getenv("API_KEYS", "")
    raw_departments = os.getenv("ALLOWED_DEPTS", "")
    if not raw_keys or not raw_departments:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API authentication is not configured",
        )

    try:
        configured_keys = json.loads(raw_keys)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API authentication configuration is invalid",
        ) from exc

    if not isinstance(configured_keys, dict) or not configured_keys:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API authentication configuration is invalid",
        )

    allowed_departments = {
        department.strip()
        for department in raw_departments.split(",")
        if department.strip()
    }
    if not allowed_departments:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Department authorization is not configured",
        )

    presented_digest = hashlib.sha256((api_key or "").encode("utf-8")).digest()
    authenticated_principal: Principal | None = None
    try:
        for configured_key, identity in configured_keys.items():
            if not isinstance(configured_key, str) or len(configured_key) < 32:
                raise ValueError("Configured API keys must contain at least 32 characters")
            principal = Principal.model_validate(
                {
                    **identity,
                    "credential_id": hashlib.sha256(
                        configured_key.encode("utf-8")
                    ).hexdigest()[:16],
                }
            )
            if principal.department not in allowed_departments:
                raise ValueError("Configured department is not allowlisted")
            matches = secrets.compare_digest(
                presented_digest,
                hashlib.sha256(configured_key.encode("utf-8")).digest(),
            )
            if matches:
                authenticated_principal = principal
    except (TypeError, ValueError, ValidationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API authentication configuration is invalid",
        ) from exc

    if authenticated_principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )
    return authenticated_principal
