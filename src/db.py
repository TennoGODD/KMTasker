# src/db.py
"""
Работа с базой данных PostgreSQL.

Параметры подключения по умолчанию заданы в DEFAULT_DB_SETTINGS, но их
можно изменить из интерфейса приложения (см. gui.py -> "Настройки БД") —
тогда они сохраняются в db_config.json рядом с программой и подтягиваются
при следующем запуске.
"""

import json
import psycopg2

from paths import DB_CONFIG_FILE

DEFAULT_DB_SETTINGS = {
    "host": "10.76.10.102",
    "port": "5432",
    "dbname": "wip_1047",
    "user": "postgres",
    "password": "postgres",
}


def _load_db_settings():
    settings = dict(DEFAULT_DB_SETTINGS)
    if DB_CONFIG_FILE.exists():
        try:
            with open(DB_CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key in DEFAULT_DB_SETTINGS:
                if key in data:
                    settings[key] = data[key]
        except Exception:
            pass  # повреждённый файл настроек — используем значения по умолчанию
    return settings


_settings = _load_db_settings()

DB_HOST = _settings["host"]
DB_PORT = _settings["port"]
DB_NAME = _settings["dbname"]
DB_USER = _settings["user"]
DB_PASSWORD = _settings["password"]


def get_db_settings():
    """Текущие параметры подключения (для отображения в окне настроек)."""
    return dict(_settings)


def save_db_settings(host, port, dbname, user, password):
    """Сохраняет новые параметры подключения на диск и применяет их сразу же
    (без перезапуска приложения)."""
    global DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD, _settings
    _settings = {
        "host": host.strip(),
        "port": str(port).strip(),
        "dbname": dbname.strip(),
        "user": user.strip(),
        "password": password,
    }
    DB_HOST = _settings["host"]
    DB_PORT = _settings["port"]
    DB_NAME = _settings["dbname"]
    DB_USER = _settings["user"]
    DB_PASSWORD = _settings["password"]
    with open(DB_CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(_settings, f, ensure_ascii=False, indent=2)


def get_connection():
    """Создаёт новое подключение к базе данных с текущими параметрами.
    connect_timeout ограничивает время ожидания при недоступном сервере —
    без него psycopg2/libpq может пытаться достучаться до хоста очень долго
    (десятки секунд), что выглядит как "зависание" интерфейса."""
    return psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
        connect_timeout=5,
    )


def test_connection():
    """Пробное подключение с ТЕКУЩИМИ (сохранёнными) параметрами."""
    try:
        conn = get_connection()
        conn.close()
        return True, None
    except Exception as e:
        return False, str(e)


def test_connection_with(host, port, dbname, user, password, timeout=5):
    """Пробное подключение с ПРОИЗВОЛЬНЫМИ параметрами (например, ещё не
    сохранёнными, которые пользователь только что ввёл в форму настроек).
    Не изменяет текущие активные настройки приложения."""
    try:
        conn = psycopg2.connect(
            host=host, port=port, dbname=dbname, user=user, password=password,
            connect_timeout=timeout,
        )
        conn.close()
        return True, None
    except Exception as e:
        return False, str(e)


def _run(query, params, fetch, conn=None):
    own_conn = conn is None
    conn = conn or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(query, params)
            if fetch == "all":
                return cur.fetchall()
            elif fetch == "one":
                return cur.fetchone()
            return None
    finally:
        if own_conn:
            conn.close()


# ---------------------------------------------------------------------------
# Справочники для интерфейса
# ---------------------------------------------------------------------------

def fetch_products(conn=None):
    """Список названий всех неархивных продуктов."""
    rows = _run(
        "SELECT name FROM products WHERE archived = false ORDER BY name",
        None, "all", conn,
    )
    return [r[0] for r in rows]


def fetch_lines(conn=None):
    """Список названий всех линий."""
    rows = _run('SELECT linename FROM "lines" ORDER BY linename', None, "all", conn)
    return [r[0] for r in rows]


def fetch_gtin(product_name, conn=None):
    """GTIN продукта по его названию (только среди неархивных)."""
    row = _run(
        "SELECT gtin FROM products WHERE name = %s AND archived = false",
        (product_name,), "one", conn,
    )
    return row[0] if row else None


def fetch_line_id(line_name, conn=None):
    """ID линии по её названию."""
    row = _run('SELECT lineid FROM "lines" WHERE linename = %s', (line_name,), "one", conn)
    return row[0] if row else None


def fetch_aggregation_levels(gtin, conn=None):
    """Список доступных уровней агрегации (int) для данного gtin, по возрастанию."""
    if not gtin:
        return []
    rows = _run(
        "SELECT DISTINCT level FROM product_aggregates WHERE gtin = %s ORDER BY level",
        (gtin,), "all", conn,
    )
    return [r[0] for r in rows]


def fetch_aggregate_names(gtin, level, conn=None):
    """Список названий агрегатов для gtin+уровень."""
    if not gtin:
        return []
    rows = _run(
        "SELECT name FROM product_aggregates WHERE gtin = %s AND level = %s ORDER BY name",
        (gtin, level), "all", conn,
    )
    return [r[0] for r in rows]


def fetch_aggregate_id_size(gtin, level, name, conn=None):
    """Возвращает (id, size) агрегата, либо (None, None), если не найден."""
    row = _run(
        "SELECT id, size FROM product_aggregates WHERE gtin = %s AND level = %s AND name = %s",
        (gtin, level, name), "one", conn,
    )
    return (row[0], row[1]) if row else (None, None)
