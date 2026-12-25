"""Settings and secret keys. They live in .env on the server, never in the browser."""

import os
from pathlib import Path

from dotenv import dotenv_values

FOLDER = Path(__file__).parent


def get_setting(name, default=None):
    return dotenv_values(FOLDER / ".env").get(name) or os.getenv(name) or default
