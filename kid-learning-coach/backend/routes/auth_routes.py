"""Auth router mounted at ``/api/auth``.

Errors from :mod:`services.auth_service` carry a ``status_code`` and a
human-friendly ``detail``; this module translates them into ``HTTPException``
with a consistent ``{"detail": str}`` envelope.
"""

from __future__ import annotations

import base64
import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from middleware.auth_middleware import require_parent_jwt
from models.auth_models import (
    GrantSummary,
    IssueGrantRequest,
    IssueGrantResponse,
    KidStartSessionRequest,
    KidStartSessionResponse,
    KillSessionRequest,
    RequestOtpRequest,
    RequestOtpResponse,
    SessionStatusResponse,
    SignupRequest,
    SignupResponse,
    VerifyOtpRequest,
    VerifyOtpResponse,
)
from services import auth_service
from services.auth_service import AuthError
from services.email_service import get_email_provider
from utils.db import get_db
from utils.jwt_helpers import JwtValidationError, ParentClaims, decode_jwt
from utils.logger import get_logger

log = get_logger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _to_http(exc: AuthError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.post("/signup", response_model=SignupResponse)
async def signup(
    req: SignupRequest, db: AsyncSession = Depends(get_db)
) -> SignupResponse:
    try:
        parent = await auth_service.signup(req, db)
    except AuthError as exc:
        raise _to_http(exc) from exc
    return SignupResponse(parent_id=str(parent.id))


@router.post("/request-otp", response_model=RequestOtpResponse)
async def request_otp(
    req: RequestOtpRequest, db: AsyncSession = Depends(get_db)
) -> RequestOtpResponse:
    provider = get_email_provider()
    try:
        ttl = await auth_service.request_otp(
            req.email, req.purpose, req.context, db, provider
        )
    except AuthError as exc:
        raise _to_http(exc) from exc
    return RequestOtpResponse(sent=True, expires_in_seconds=ttl)


@router.post("/verify-otp", response_model=VerifyOtpResponse)
async def verify_otp(
    req: VerifyOtpRequest, db: AsyncSession = Depends(get_db)
) -> VerifyOtpResponse:
    try:
        parent = await auth_service.verify_otp(req.email, req.code, req.purpose, db)
        sess, token = await auth_service.issue_parent_session(parent, db)
    except AuthError as exc:
        raise _to_http(exc) from exc
    children = await auth_service.list_children_summary(parent.id, db)
    return VerifyOtpResponse(
        jwt=token,
        expires_at=sess.expires_at,
        wrapped_master_key=parent.wrapped_master_key,
        wrapped_master_key_nonce=parent.wrapped_master_key_nonce,
        salt=parent.kdf_salt,
        kdf_iterations=parent.kdf_iterations,
        parent_id=str(parent.id),
        children=children,
    )


# Long-lived (1-year), opaque, HttpOnly cookie used to dedupe a same-browser
# revisit onto a single ``devices`` row even when the volatile fingerprint
# fields drift. The cookie value is purely a stability anchor — it is NOT
# auth, it carries no PII, and tampering with it just creates a new pending
# Device row that goes through the standard OTP-approval path.
_DEVICE_COOKIE_NAME = "klc_device"
_DEVICE_COOKIE_MAX_AGE = 60 * 60 * 24 * 365


@router.post("/child-session", response_model=KidStartSessionResponse)
async def child_session(
    req: KidStartSessionRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    klc_device: str | None = Cookie(default=None, alias=_DEVICE_COOKIE_NAME),
) -> KidStartSessionResponse:
    provider = get_email_provider()
    # Seed the stability cookie on first contact. Subsequent kid-tab POSTs
    # from the SAME browser carry the cookie back to us; the value is the
    # tie-breaker that makes ``compute_fingerprint_hash`` collapse the kid's
    # second tab onto the same Device row even if Chrome bumped its UA.
    stable_id = klc_device or secrets.token_urlsafe(32)
    if klc_device is None:
        response.set_cookie(
            key=_DEVICE_COOKIE_NAME,
            value=stable_id,
            max_age=_DEVICE_COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=False,
            path="/",
        )
    try:
        return await auth_service.start_child_session(
            req.link_nonce, req.fingerprint, db, provider,
            stable_device_id=stable_id,
        )
    except AuthError as exc:
        raise _to_http(exc) from exc


@router.post("/kill-session", status_code=status.HTTP_204_NO_CONTENT)
async def kill_session(
    req: KillSessionRequest,
    claims: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> None:
    try:
        await auth_service.kill_child_session(
            uuid.UUID(claims.parent_id), uuid.UUID(req.child_session_id), db
        )
    except AuthError as exc:
        raise _to_http(exc) from exc


@router.get("/session-status", response_model=SessionStatusResponse)
async def session_status(
    authorization: str = Header(..., alias="Authorization"),
    db: AsyncSession = Depends(get_db),
) -> SessionStatusResponse:
    """Accepts a parent or child JWT — returns activity / expiry info."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401, detail="Missing or malformed Authorization header."
        )
    token = authorization[len("Bearer "):].strip()
    claims_dict: dict[str, Any] | None = None
    try:
        claims_dict = decode_jwt(token, "parent")
    except JwtValidationError:
        try:
            claims_dict = decode_jwt(token, "child")
        except JwtValidationError:
            claims_dict = None
    if claims_dict is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    try:
        result = await auth_service.session_status(str(claims_dict["jti"]), db)
    except AuthError as exc:
        raise _to_http(exc) from exc
    return SessionStatusResponse(
        active=bool(result["active"]),
        role=result["role"],
        expires_at=result["expires_at"],
        subject_id=str(result["subject_id"]),
    )


@router.post("/grants/issue", response_model=IssueGrantResponse)
async def grants_issue(
    req: IssueGrantRequest,
    claims: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> IssueGrantResponse:
    try:
        plaintext_key = base64.b64decode(req.child_key_b64)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid child_key_b64.") from exc
    parent_session = await auth_service.get_parent_session_by_jti(claims.jti, db)
    try:
        grant = await auth_service.issue_grant(
            uuid.UUID(claims.parent_id),
            uuid.UUID(req.child_id),
            plaintext_key,
            req.days,
            parent_session,
            db,
        )
    except AuthError as exc:
        raise _to_http(exc) from exc
    return IssueGrantResponse(grant_id=str(grant.id), expires_at=grant.expires_at)


@router.get("/grants", response_model=list[GrantSummary])
async def grants_list(
    claims: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> list[GrantSummary]:
    rows = await auth_service.list_grants(uuid.UUID(claims.parent_id), db)
    return [
        GrantSummary(
            grant_id=str(g.id),
            child_id=str(g.child_id),
            issued_at=g.issued_at,
            expires_at=g.expires_at,
            revoked_at=g.revoked_at,
        )
        for g in rows
    ]


@router.delete("/grants/{grant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def grants_revoke(
    grant_id: str,
    claims: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> None:
    try:
        await auth_service.revoke_grant(
            uuid.UUID(claims.parent_id), uuid.UUID(grant_id), db
        )
    except AuthError as exc:
        raise _to_http(exc) from exc
