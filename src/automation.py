# src/automation.py
"""
Создание заданий в системе.

Раньше этот модуль управлял окном DMC Manager через pywinauto/pyautogui.
Теперь задание создаётся напрямую в базе данных набором SQL-запросов,
эквивалентных следующей логике:

  1) находим gtin продукта и id линии по их названиям;
  2) если агрегация не выбрана — amount = введённое количество;
     если агрегация выбрана — по цепочке уровней 0..level умножаем
     размеры агрегатов и получаем итоговое количество КМ (amount),
     а также список id агрегатов (для tasks_dimensions) и список
     "физических" unit_id на каждом уровне (для таблицы aggregates);
  3) всё это вставляется одной транзакцией: tasks -> tasks_dimensions
     -> aggregates.
"""

import time
import random
import string
from datetime import datetime

from psycopg2.extras import execute_values

import db
from paths import LOG_DIR

LOG_FILE = str(LOG_DIR / "kmtasker_log.txt")


def log(message):
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%H:%M:%S')} - {message}\n")


class AggregationError(Exception):
    """Ошибка при расчёте структуры агрегации (не найден агрегат и т.п.)."""
    pass


def generate_unit_id(gtin: str) -> str:
    """Генерирует уникальный unit_id в формате '010' + 14 цифр gtin +
    ддммгг + 8 случайных букв/цифр."""
    date_part = datetime.now().strftime("%d%m%y")
    random_part = "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
    gtin_digits = gtin[-14:] if len(gtin) >= 14 else gtin.zfill(14)
    return f"010{gtin_digits}{date_part}{random_part}"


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

    Возвращает (amount, dims, aggregate_rows):
      amount          — итоговое количество КМ (int)
      dims            — список aggr_id для tasks_dimensions, для уровней
                        0..level по возрастанию
      aggregate_rows  — список кортежей (unit_id, level, parent_id, status)
                        для вставки в таблицу aggregates
    """
    if level is None:
        return quantity, [], []

    sizes = {}
    ids = {}
    for lv in range(0, level + 1):
        name = agg_names.get(lv)
        if not name:
            raise AggregationError(f"Не выбран агрегат для уровня {lv}")
        agg_id, size = db.fetch_aggregate_id_size(gtin, lv, name, conn=conn)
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

    aggregate_rows = []
    for lv in range(level, -1, -1):
        for _ in range(counts[lv]):
            aggregate_rows.append((generate_unit_id(gtin), lv, None, 10))

    return amount, dims, aggregate_rows


class TaskExecutor:
    """Заменяет собой прежнего DMCManagerBot. Вместо управления окном
    приложения открывает соединение с БД и создаёт задания SQL-запросами."""

    def __init__(self):
        self.conn = None

    def start(self):
        log("Подключение к базе данных...")
        self.conn = db.get_connection()
        log("Подключение к базе данных установлено")

    def create_task(self, product_name, line_name, level, agg_names, quantity, use_printed_dm):
        log(
            f"Создание задания: продукт='{product_name}', линия='{line_name}', "
            f"уровень={level}, агрегаты={agg_names}, кол-во={quantity}, "
            f"типографские_КМ={use_printed_dm}"
        )
        if self.conn is None:
            raise RuntimeError("Нет подключения к базе данных. Сначала вызовите start().")

        gtin = db.fetch_gtin(product_name, conn=self.conn)
        if not gtin:
            raise RuntimeError(f"Продукт '{product_name}' не найден в базе данных (нет gtin)")

        line_id = db.fetch_line_id(line_name, conn=self.conn)
        if line_id is None:
            raise RuntimeError(f"Линия '{line_name}' не найдена в базе данных")

        amount, dims, aggregate_rows = calculate_structure(
            gtin, level, agg_names, quantity, conn=self.conn
        )
        log(f"Рассчитано: amount={amount}, tasks_dimensions={dims}, строк в aggregates={len(aggregate_rows)}")

        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO tasks (product, mandate, date, expiration_date, line, amount, use_printed_dm)
                    VALUES (%s, current_date, current_date, current_date + interval '1 year', %s, %s, %s)
                    RETURNING taskid
                    """,
                    (gtin, line_id, amount, use_printed_dm),
                )
                taskid = cur.fetchone()[0]

                if dims:
                    execute_values(
                        cur,
                        "INSERT INTO tasks_dimensions (taskid, aggr_id) VALUES %s",
                        [(taskid, aggr_id) for aggr_id in dims],
                    )

                if aggregate_rows:
                    now = datetime.now()
                    execute_values(
                        cur,
                        "INSERT INTO aggregates (unit_id, level, parent_id, datetime, taskid, status) VALUES %s",
                        [
                            (unit_id, lvl, parent_id, now, taskid, status)
                            for (unit_id, lvl, parent_id, status) in aggregate_rows
                        ],
                    )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        log(f"Задание создано успешно, taskid={taskid}")
        return taskid

    def stop(self):
        if self.conn:
            try:
                self.conn.close()
                log("Соединение с базой данных закрыто")
            except Exception as e:
                log(f"Ошибка при закрытии соединения: {e}")
            finally:
                self.conn = None
