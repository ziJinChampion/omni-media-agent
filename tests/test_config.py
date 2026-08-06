"""Tests for environment-backed application settings."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_settings_reads_credential_key(monkeypatch):
    monkeypatch.setenv("OMNI_CREDENTIAL_KEY", "test-key")

    from core.config import Settings

    assert Settings().credential_key == "test-key"


def test_settings_reads_explicit_cors_origins(monkeypatch) -> None:
    """Deployments can narrow the local-console origin allowlist explicitly."""
    monkeypatch.setenv(
        "OMNI_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    )

    from core.config import Settings

    assert Settings().cors_origins == (
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    )


def test_host_settings_loads_local_dotenv_without_exporting_values(tmp_path) -> None:
    """The documented host commands must see the root `.env` automatically."""
    (tmp_path / ".env").write_text(
        "DATABASE_URL=postgresql+psycopg://omni:omni_local@localhost:5432/omni_media\n"
        "OMNI_CREDENTIAL_KEY=local-test-key\n",
        encoding="utf-8",
    )
    environment = dict(os.environ)
    environment.pop("DATABASE_URL", None)
    environment.pop("OMNI_CREDENTIAL_KEY", None)
    environment["PYTHONPATH"] = str(ROOT)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from core.config import Settings; "
            "settings = Settings(); "
            "print(json.dumps({'url': settings.database_url, 'key': settings.credential_key}))",
        ],
        cwd=tmp_path,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )

    assert json.loads(result.stdout) == {
        "url": "postgresql+psycopg://omni:omni_local@localhost:5432/omni_media",
        "key": "local-test-key",
    }


def test_alembic_cli_accepts_normal_percent_encoded_database_url() -> None:
    """Users must not double percent escapes before Alembic reads Settings."""
    environment = dict(os.environ)
    environment["DATABASE_URL"] = (
        "postgresql+psycopg://omni:pa%40ss@localhost:5432/omni_media_test"
    )
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "20260804_0004", "--sql"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "CREATE TABLE accounts" in result.stdout
