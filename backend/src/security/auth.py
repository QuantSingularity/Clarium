"""API key authentication with two roles, optional expiry and jurisdictions."""

import hmac
from dataclasses import dataclass
from datetime import date
from typing import Dict, Optional, Tuple

from fastapi import Depends, HTTPException
from fastapi.security import APIKeyHeader

from ..config import APIKey, settings
from ..services import metrics

_header = APIKeyHeader(name="X-API-Key", auto_error=False)


@dataclass(frozen=True)
class Principal:
    name: str
    role: str
    jurisdictions: Tuple[str, ...] = ()  # empty only for administrators


def _lookup(candidate: str, keys: Dict[str, APIKey]) -> Optional[APIKey]:
    for key, details in keys.items():
        if hmac.compare_digest(candidate.encode(), key.encode()):
            if details.expires and date.today() > details.expires:
                return None
            return details
    return None


def require_service(api_key: Optional[str] = Depends(_header)) -> Principal:
    """Allow service callers and administrators."""
    if api_key:
        admin = _lookup(api_key, settings.admin_keys)
        if admin:
            return Principal(admin.name, "admin")
        service = _lookup(api_key, settings.service_keys)
        if service:
            allowed = service.jurisdictions or (settings.default_jurisdiction.upper(),)
            return Principal(service.name, "service", allowed)
    metrics.AUTH_FAILURES.inc()
    raise HTTPException(401, "Missing, invalid or expired API key")


def require_admin(principal: Principal = Depends(require_service)) -> Principal:
    if principal.role != "admin":
        raise HTTPException(403, "Administrator access required")
    return principal
