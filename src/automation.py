# src/automation.py
"""
Создание заданий.

Задание создаётся через официальный REST API DMC (эндпоинты
/api/v2/tasks/ — создание задания и агрегации одной транзакцией через
поле aggr_id, /api/v2/aggregates/ — физические коды агрегатов), а НЕ
прямой SQL-вставкой в базу. Причина: у задания есть служебные поля
(marking_system, crpt_mod, include_printed_dm и другие, не описанные в
документации), которые заполняет исключительно внутренняя бизнес-логика
DMC при создании через API — при прямой вставке в БД они оставались NULL
и это ломало последующее чтение задания через GET /api/v2/tasks/{id}
(ошибка "pydantic validation error").

Чтение справочников (продукты/линии/агрегаты) по-прежнему идёт напрямую в
БД через db.py — это read-only операции без побочных эффектов, там таких
проблем нет.
"""

import calendar
import json
import time
import random
import string
import requests
from datetime import date

import db
from paths import LOG_DIR, API_CONFIG_FILE

LOG_FILE = str(LOG_DIR / "kmtasker_log.txt")


def log(message):
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%H:%M:%S')} - {message}\n")


class AggregationError(Exception):
    """Ошибка при расчёте структуры агрегации (не найден агрегат и т.п.)."""
    pass


class DMCApiError(Exception):
    """Ошибка при обращении к REST API DMC."""
    pass


# ---------------------------------------------------------------------------
# Настройки подключения к REST API DMC (хранятся отдельно от настроек БД)
# ---------------------------------------------------------------------------

DEFAULT_API_SETTINGS = {
    "api_host": "localhost",
    "api_port": "8025",
}


def _load_api_settings():
    settings = dict(DEFAULT_API_SETTINGS)
    if API_CONFIG_FILE.exists():
        try:
            with open(API_CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key in DEFAULT_API_SETTINGS:
                if key in data:
                    settings[key] = data[key]
        except Exception:
            pass
    return settings


_api_settings = _load_api_settings()


def get_api_settings():
    """Текущие параметры REST API (для отображения в окне настроек)."""
    return dict(_api_settings)


def save_api_settings(api_host, api_port):
    """Сохраняет параметры REST API на диск и применяет сразу же."""
    global _api_settings
    _api_settings = {"api_host": api_host.strip(), "api_port": str(api_port).strip()}
    with open(API_CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(_api_settings, f, ensure_ascii=False, indent=2)


def test_api_connection(api_host, api_port, timeout=5):
    """Пробный запрос к REST API DMC (список линий) — используется кнопкой
    'Проверить API'. Возвращает (True, None) при успехе или (False, ошибка)."""
    try:
        url = f"http://{api_host}:{api_port}/api/v2/lines/?size=1&number=0"
        resp = requests.get(url, timeout=timeout)
        if resp.status_code != 200:
            return False, f"HTTP {resp.status_code}: {resp.text[:300]}"
        data = resp.json()
        if not data.get("success", True):
            return False, f"API вернул success=false: {data}"
        return True, None
    except Exception as e:
        return False, str(e)


# ---------------------------------------------------------------------------
# Генерация физических кодов агрегатов
# ---------------------------------------------------------------------------

def generate_unit_id(gtin: str) -> str:
    """Генерирует уникальный unit_id в формате '010' + 14 цифр gtin +
    ддммгг + 8 случайных букв/цифр."""
    from datetime import datetime
    date_part = datetime.now().strftime("%d%m%y")
    random_part = "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
    gtin_digits = gtin[-14:] if len(gtin) >= 14 else gtin.zfill(14)
    return f"010{gtin_digits}{date_part}{random_part}"


def _add_months(base: date, months: int) -> date:
    """Прибавляет месяцы к дате, с приведением дня к последнему дню
    результирующего месяца, если исходный день туда не помещается
    (например, 31 января + 1 месяц -> 28/29 февраля)."""
    month_index = base.month - 1 + months
    year = base.year + month_index // 12
    month = month_index % 12 + 1
    day = min(base.day, calendar.monthrange(year, month)[1])
    return base.replace(year=year, month=month, day=day)


def _add_years(base: date, years: int) -> date:
    """Прибавляет годы; 29 февраля в невисокосный год сдвигается на 28-е."""
    try:
        return base.replace(year=base.year + years)
    except ValueError:
        return base.replace(year=base.year + years, day=28)


def compute_expiration_date(mandate: date, lifetime, lifetime_unit) -> date | None:
    """Срок годности = mandate (дата производства) + lifetime единиц
    lifetime_unit ('DAYS' / 'MONTHS' / 'YEARS' — libs/dmcObjects/products.py
    LifetimeUnit в DMC). Возвращает None, если срок годности не задан у
    продукта (lifetime пуст/0) или единица измерения не распознана —
    тогда expiration_date в задание просто не отправляется."""
    if not lifetime:
        return None
    unit = (lifetime_unit or "").strip().upper()
    if unit == "DAYS":
        from datetime import timedelta
        return mandate + timedelta(days=lifetime)
    if unit == "MONTHS":
        return _add_months(mandate, lifetime)
    if unit == "YEARS":
        return _add_years(mandate, lifetime)
    return None


def calculate_structure(gtin, level, agg_names, quantity, conn=None):
    """
    Рассчитывает итоговую структуру задания.

    Параметры:
      gtin       — gtin продукта
      level      — выбранный пользователем верхний уровень агрегации
                   (int) или None ("без агрегации")
      agg_names  — {уровень(int): название агрегата}, должны быть
                   заполнены для всех уровней от 0 до level включительно
      quantity   — количество единиц ВЕРХНЕГО (выбранного) уровня;
                   если level is None — это количество КМ напрямую

    Возвращает (amount, dims):
      amount  — итоговое количество КМ (int), идёт в поле "amount"
      dims    — список aggr_id (id из product_aggregates) для уровней
                0..level по возрастанию, идёт в поле "aggr_id"

    Физические коды агрегатов (SSCC и т.п.) сами по себе НЕ генерируются —
    DMC создаёт их самостоятельно на основе переданных amount и aggr_id,
    когда получает такое задание через API.
    """
    if level is None:
        return quantity, []

    sizes = {}
    ids = {}
    for lv in range(0, level + 1):
        name = agg_names.get(lv)
        if not name:
            raise AggregationError(f"Не выбран агрегат для уровня {lv}")
        agg_id, size, _ = db.fetch_aggregate_details(gtin, lv, name, conn=conn)
        if agg_id is None:
            raise AggregationError(f"Агрегат '{name}' (уровень {lv}) не найден в базе данных")
        sizes[lv] = size
        ids[lv] = agg_id

    # Количество штук на каждом уровне: сверху вниз, каждый следующий
    # (более низкий) уровень получается умножением на размер уровня выше.
    counts = {level: quantity}
    for lv in range(level - 1, -1, -1):
        counts[lv] = counts[lv + 1] * sizes[lv + 1]

    amount = counts[0] * sizes[0]
    dims = [ids[lv] for lv in range(0, level + 1)]

    return amount, dims


# ---------------------------------------------------------------------------
# Создание задания через REST API
# ---------------------------------------------------------------------------

class TaskExecutor:
    """Создаёт задания через REST API DMC (см. docstring модуля)."""

    def __init__(self):
        self.session = None

    def start(self):
        log("Открытие HTTP-сессии к REST API DMC...")
        self.session = requests.Session()

    def _base_url(self):
        s = get_api_settings()
        return f"http://{s['api_host']}:{s['api_port']}"

    def _post(self, path, payload):
        if self.session is None:
            raise RuntimeError("Сессия к API не открыта. Сначала вызовите start().")
        url = f"{self._base_url()}{path}"
        try:
            # (5, 20) — 5 секунд на установку соединения, до 20 секунд на ответ.
            resp = self.session.post(url, json=payload, timeout=(5, 20))
        except requests.RequestException as e:
            raise DMCApiError(f"Не удалось подключиться к API DMC ({url}): {e}")
        return self._parse_response(resp, url)

    @staticmethod
    def _parse_response(resp, url):
        try:
            data = resp.json()
        except Exception:
            raise DMCApiError(f"API DMC вернул не-JSON ответ ({url}), HTTP {resp.status_code}: {resp.text[:300]}")
        if resp.status_code >= 400 or not data.get("success", True):
            detail = data.get("data", data)
            raise DMCApiError(f"Ошибка API DMC ({url}), HTTP {resp.status_code}: {detail}")
        return data.get("data", data)

    def create_task(self, product_name, line_name, level, agg_names, quantity, use_printed_dm,
                    marking_system=None, shift_number=None, stock_number=None, boiler_number=None):
        log(
            f"Создание задания: продукт='{product_name}', линия='{line_name}', "
            f"уровень={level}, агрегаты={agg_names}, кол-во={quantity}, "
            f"типографские_КМ={use_printed_dm}, маркировка={marking_system}, "
            f"смена={shift_number}, партия={stock_number}, варка={boiler_number}"
        )

        gtin = db.fetch_gtin(product_name)
        if not gtin:
            raise RuntimeError(f"Продукт '{product_name}' не найден в базе данных (нет gtin)")

        line_id = db.fetch_line_id(line_name)
        if line_id is None:
            raise RuntimeError(f"Линия '{line_name}' не найдена в базе данных")

        amount, dims = calculate_structure(gtin, level, agg_names, quantity)
        log(f"Рассчитано: amount={amount}, aggr_id={dims}")

        today_date = date.today()
        today = today_date.isoformat()

        lifetime, lifetime_unit = db.fetch_product_lifetime(gtin)
        expiration_date = compute_expiration_date(today_date, lifetime, lifetime_unit)
        if expiration_date:
            log(
                f"Срок годности: lifetime={lifetime} {lifetime_unit} от "
                f"{today} -> expiration_date={expiration_date.isoformat()}"
            )
        else:
            log(f"Срок годности у продукта не задан (lifetime={lifetime}, "
                f"lifetime_unit={lifetime_unit}) — expiration_date не отправляется")

        task_payload = {
            "product": gtin,
            "mandate": today,
            "line": line_id,
            "date": today,
            "amount": amount,
            "use_printed_dm": use_printed_dm,
            "marking_system": marking_system or "CZ",
        }
        if expiration_date:
            task_payload["expiration_date"] = expiration_date.isoformat()
        if shift_number:
            task_payload["shift_number"] = shift_number
        if stock_number:
            task_payload["stock_number"] = stock_number
        if boiler_number:
            task_payload["boiler_number"] = boiler_number
        if dims:
            task_payload["aggr_id"] = dims

        # Физические коды агрегатов (SSCC) генерировать и отправлять не
        # нужно — DMC создаёт их сама на основе amount и aggr_id.
        task_data = self._post("/api/v2/tasks/", task_payload)
        taskid = task_data.get("taskid")
        if taskid is None:
            raise DMCApiError(f"API DMC не вернул taskid в ответе: {task_data}")
        if dims:
            log(f"Задание создано через API (с агрегацией aggr_id={dims}), taskid={taskid}")
        else:
            log(f"Задание создано через API, taskid={taskid}")

        return taskid

    def stop(self):
        if self.session:
            try:
                self.session.close()
                log("HTTP-сессия к API DMC закрыта")
            except Exception as e:
                log(f"Ошибка при закрытии сессии: {e}")
            finally:
                self.session = None
