# src/paths.py

import sys
from pathlib import Path


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):

        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
LOG_DIR = BASE_DIR / "logs"
QUEUE_FILE = BASE_DIR / "queue.json"
DB_CONFIG_FILE = BASE_DIR / "db_config.json"
API_CONFIG_FILE = BASE_DIR / "api_config.json"

LOG_DIR.mkdir(exist_ok=True)
