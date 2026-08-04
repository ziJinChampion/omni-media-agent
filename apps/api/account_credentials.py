"""Xiaohongshu credential endpoints that expose redacted metadata only."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy.orm import Session

from apps.api.deps import get_accounts_config_path, get_credential_cipher, get_db
from core.accounts.credentials import CredentialRepository
from core.models.schemas import AccountConfig, Platform
from core.scheduler.scheduler import load_account_configs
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


def _get_xhs_account(name: str) -> AccountConfig:
    account = next(
        (account for account in load_account_configs(get_accounts_config_path()) if account.name == name),
        None,
    )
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
    _get_xhs_account(name)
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
    account = _get_xhs_account(name)
    credential = CredentialRepository(session, cipher).upsert(
        account_name=account.name,
        platform=account.platform,
        login_identifier=payload.login_identifier,
        password=payload.password,
    )
    session.commit()
    return credential.model_dump(mode="json")
