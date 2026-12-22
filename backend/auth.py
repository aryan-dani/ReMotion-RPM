from __future__ import annotations

import hmac
from typing import Optional

from fastapi import Header, HTTPException, Query, status

from .config import load_config


def _token_matches(provided: Optional[str]) -> bool:
    if not provided:
        return False
    expected = str(load_config()["resolved_api_token"])
    return hmac.compare_digest(provided.strip(), expected.strip())


def require_api_token(authorization: Optional[str] = Header(default=None)) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer API token",
        )
    token = authorization.split(" ", 1)[1]
    if not _token_matches(token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API token",
        )
    return token


def verify_ws_token(token: Optional[str] = Query(default=None)) -> bool:
    return _token_matches(token)
