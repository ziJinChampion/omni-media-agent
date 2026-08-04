"""Tests for environment-backed application settings."""


def test_settings_reads_credential_key(monkeypatch):
    monkeypatch.setenv("OMNI_CREDENTIAL_KEY", "test-key")

    from core.config import Settings

    assert Settings().credential_key == "test-key"
