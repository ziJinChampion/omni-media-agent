"""Versioned encryption helpers for account credentials."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class CredentialConfigurationError(ValueError):
    """Raised when credential encryption cannot be configured safely."""


class CredentialCipher:
    """Encrypt and decrypt credentials using the version-one Fernet format."""

    _VERSION_PREFIX = "v1:"

    def __init__(self, key: str) -> None:
        if not key:
            raise CredentialConfigurationError("OMNI_CREDENTIAL_KEY must not be empty")
        self._fernet = Fernet(key.encode())

    def encrypt(self, value: str) -> str:
        """Return a version-prefixed Fernet token for ``value``."""
        return f"{self._VERSION_PREFIX}{self._fernet.encrypt(value.encode()).decode()}"

    def decrypt(self, token: str) -> str:
        """Decrypt a version-one Fernet token."""
        if not token.startswith(self._VERSION_PREFIX):
            raise InvalidToken
        return self._fernet.decrypt(token[len(self._VERSION_PREFIX):].encode()).decode()


def mask_identifier(value: str) -> str:
    """Return a safe display value for phone, email, and other identifiers."""
    if value.isdigit() and len(value) == 11:
        return f"{value[:3]}****{value[-4:]}"
    if "@" in value:
        local_part, domain = value.split("@", 1)
        return f"{local_part[:2]}***@{domain}"
    if len(value) <= 2:
        return "*" * len(value)
    return f"{value[0]}***{value[-1]}"
