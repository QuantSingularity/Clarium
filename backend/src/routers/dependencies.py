from typing import Dict, Optional

from fastapi import Depends, Header, HTTPException, Query

from ..config import settings
from ..security.auth import Principal, require_service
from ..services.rule_engine import get_rule_engine


def rules_for(code: str) -> Dict:
    """Unknown codes are rejected, never silently skipped."""
    rules = get_rule_engine().get(code)
    if not rules:
        raise HTTPException(422, f"No rules defined for jurisdiction '{code}'")
    return rules


def resolve_jurisdictions(
    principal: Principal = Depends(require_service),
    x_jurisdiction: Optional[str] = Header(None),
    jurisdiction: Optional[str] = Query(None),
) -> Dict[str, Dict]:
    """
    Return {code: rules} that apply to this caller.

    A service key can only narrow the request to a jurisdiction it is bound to.
    If it is bound to several and names none, all of them apply.
    """
    requested = (x_jurisdiction or jurisdiction or "").upper()
    if principal.role == "admin":
        codes = [requested or settings.default_jurisdiction.upper()]
    elif requested:
        if requested not in principal.jurisdictions:
            raise HTTPException(403, f"This API key cannot use '{requested}'")
        codes = [requested]
    else:
        codes = list(principal.jurisdictions)
    return {code: rules_for(code) for code in codes}


def client_ip(request) -> Optional[str]:
    return getattr(request.state, "client_ip", None) or (
        request.client.host if request.client else None
    )
