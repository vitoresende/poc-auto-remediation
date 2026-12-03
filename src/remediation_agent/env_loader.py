"""Shared environment loader supporting Cloud Run mounted secrets (`/secrets/.env`) and local `.env`."""

import os
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CLOUD_SECRET_ENV_PATH = Path("/secrets/.env")


def load_runtime_env() -> None:
    """
    Load environment variables without overriding already-exported OS variables.

    Precedence:
    1. Existing process environment variables (highest priority).
    2. Custom `DOTENV_PATH` or Cloud Run mounted secret at `/secrets/.env`.
    3. Local repository `.env` file (for local development).
    """
    custom_path = os.environ.get("DOTENV_PATH", "").strip()
    if custom_path and Path(custom_path).is_file():
        load_dotenv(custom_path, override=False)

    if DEFAULT_CLOUD_SECRET_ENV_PATH.is_file():
        load_dotenv(DEFAULT_CLOUD_SECRET_ENV_PATH, override=False)

    local_env = REPO_ROOT / ".env"
    if local_env.is_file():
        load_dotenv(local_env, override=False)
