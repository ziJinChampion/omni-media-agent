"""Xiaohongshu credential endpoints that expose redacted metadata only."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy.orm import Session

from apps.api.deps import (
    get_credential_cipher,
    get_db,
    get_interactive_login_service,
)
from core.accounts.credentials import CredentialRepository
from core.accounts.login import (
    InteractiveLoginService,
    LoginAlreadyRunningError,
    LoginNotFoundError,
)
from core.accounts.repository import AccountRepository
from core.models.schemas import AccountConfig, Platform
from core.security.credentials import CredentialCipher

class CredentialValidationRoute(APIRoute):
    """Keep credential validation errors from reflecting request values."""

    def get_route_handler(self):
        original_route_handler = super().get_route_handler()

        async def redacted_route_handler(request: Request):
            try:
                return await original_route_handler(request)
            except RequestValidationError:
                return JSONResponse(
                    status_code=422,
                    content={"detail": "invalid credential request"},
                )

        return redacted_route_handler


router = APIRouter(prefix="/accounts", route_class=CredentialValidationRoute)


class CredentialUpsertRequest(BaseModel):
    login_identifier: str
    password: str | None = None


def _get_xhs_account(name: str, session: Session) -> AccountConfig:
    account = AccountRepository(session).get(name)
    if account is None:
        raise HTTPException(status_code=404, detail=f"account {name} not found")
    if account.platform is not Platform.XHS:
        raise HTTPException(
            status_code=409,
            detail=f"account {name} is not configured for xhs",
        )
    return account


@router.get("/{name}/credentials")
def get_credentials(
    name: str,
    session: Session = Depends(get_db),
    cipher: CredentialCipher = Depends(get_credential_cipher),
) -> dict:
    _get_xhs_account(name, session)
    credential = CredentialRepository(session, cipher).get_public(name)
    if credential is None:
        raise HTTPException(
            status_code=404,
            detail=f"credentials for account {name} not found",
        )
    return credential.model_dump(mode="json")


@router.post("/{name}/credentials")
def upsert_credentials(
    name: str,
    payload: CredentialUpsertRequest,
    session: Session = Depends(get_db),
    cipher: CredentialCipher = Depends(get_credential_cipher),
) -> dict:
    account = _get_xhs_account(name, session)
    credential = CredentialRepository(session, cipher).upsert(
        account_name=account.name,
        platform=account.platform,
        login_identifier=payload.login_identifier,
        password=payload.password,
    )
    session.commit()
    return credential.model_dump(mode="json")


@router.post("/{name}/xhs/login", status_code=status.HTTP_202_ACCEPTED)
def start_xhs_login(
    name: str,
    session: Session = Depends(get_db),
    service: InteractiveLoginService = Depends(get_interactive_login_service),
) -> dict[str, str]:
    """Launch a headed, human-operated login and return its polling identifier."""
    _get_xhs_account(name, session)
    try:
        return {"login_id": service.start(name)}
    except LoginAlreadyRunningError as exc:
        raise HTTPException(status_code=409, detail="interactive login already running") from exc


@router.get("/{name}/xhs/login/{login_id}")
def get_xhs_login(
    name: str,
    login_id: str,
    session: Session = Depends(get_db),
    service: InteractiveLoginService = Depends(get_interactive_login_service),
) -> dict:
    """Poll a human-assisted login without exposing browser or credential data."""
    _get_xhs_account(name, session)
    try:
        return service.get(name, login_id).model_dump(mode="json")
    except LoginNotFoundError as exc:
        raise HTTPException(status_code=404, detail="interactive login not found") from exc
