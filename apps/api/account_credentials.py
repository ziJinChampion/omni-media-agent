"""Xiaohongshu credential endpoints that expose redacted metadata only."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from apps.api.deps import get_accounts_config_path, get_credential_cipher, get_db
from core.accounts.credentials import CredentialRepository
from core.models.schemas import AccountConfig, Platform
from core.scheduler.scheduler import load_account_configs
from core.security.credentials import CredentialCipher

router = APIRouter(prefix="/accounts")


class CredentialUpsertRequest(BaseModel):
    login_identifier: str
    password: str | None = None


async def _parse_credential_request(request: Request) -> CredentialUpsertRequest:
    """Validate credentials without reflecting invalid values in a 422 response."""
    try:
        return CredentialUpsertRequest.model_validate(await request.json())
    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError):
        raise HTTPException(
            status_code=422, detail="invalid credential request"
        ) from None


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
async def upsert_credentials(
    name: str,
    request: Request,
    session: Session = Depends(get_db),
    cipher: CredentialCipher = Depends(get_credential_cipher),
) -> dict:
    account = _get_xhs_account(name)
    payload = await _parse_credential_request(request)
    credential = CredentialRepository(session, cipher).upsert(
        account_name=account.name,
        platform=account.platform,
        login_identifier=payload.login_identifier,
        password=payload.password,
    )
    session.commit()
    return credential.model_dump(mode="json")
