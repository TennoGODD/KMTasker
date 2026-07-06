# src/paths.py
"""
Единое место, откуда берутся все пути приложения (логи, очередь, настройки
БД). Учитывает режим "собранного .exe" через PyInstaller: если приложение
запущено как frozen-исполняемый файл, все данные хранятся РЯДОМ С .EXE
(sys.executable), а не во временной папке распаковки (sys._MEIPASS) —
иначе логи/очередь/настройки терялись бы после каждого запуска.
"""

import sys
from pathlib import Path


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        # PyInstaller (--onefile и обычный): .exe физически лежит здесь,
        # даже если ресурсы распакованы во временную папку sys._MEIPASS.
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
LOG_DIR = BASE_DIR / "logs"
QUEUE_FILE = BASE_DIR / "queue.json"
DB_CONFIG_FILE = BASE_DIR / "db_config.json"

LOG_DIR.mkdir(exist_ok=True)
