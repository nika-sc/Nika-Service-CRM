"""Архивирование устройств: счётчики, удаление, восстановление и карточка архивного клиента."""

import importlib.util
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import create_app
from app.config import Config
from app.database.queries.customer_queries import CustomerQueries
from app.database.queries.device_queries import DeviceQueries
from app.models.customer import Customer
from app.models.device import Device
from app.services.customer_service import CustomerService
from app.services.device_service import DeviceService

ROOT = Path(__file__).resolve().parents[1]


class _TestConfig(Config):
    TESTING = True
    TRUSTED_HOSTS = ["localhost", "127.0.0.1"]
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False


# Схема повторяет только те таблицы/колонки, которые читают карточка клиента,
# счётчики устройств и страница истории.
SCHEMA = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT,
    phone TEXT,
    email TEXT,
    created_at TEXT,
    updated_at TEXT,
    customer_kind TEXT,
    inn TEXT,
    kpp TEXT,
    ogrn TEXT,
    legal_name TEXT,
    legal_address TEXT,
    bank_name TEXT,
    bik TEXT,
    checking_account TEXT,
    corr_account TEXT,
    is_deleted INTEGER DEFAULT 0,
    deleted_at TEXT,
    deleted_by INTEGER,
    deleted_reason TEXT,
    portal_enabled INTEGER DEFAULT 0,
    portal_password_hash TEXT,
    portal_password_changed INTEGER DEFAULT 0
);
CREATE TABLE devices (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER,
    device_type_id INTEGER,
    device_brand_id INTEGER,
    serial_number TEXT,
    password TEXT,
    symptom_tags TEXT,
    appearance_tags TEXT,
    comment TEXT,
    created_at TEXT,
    is_deleted INTEGER DEFAULT 0,
    deleted_at TEXT,
    deleted_by INTEGER,
    deleted_reason TEXT
);
CREATE TABLE device_types (
    id INTEGER PRIMARY KEY,
    name TEXT
);
CREATE TABLE device_brands (
    id INTEGER PRIMARY KEY,
    name TEXT
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    order_id TEXT,
    customer_id INTEGER,
    device_id INTEGER,
    status_id INTEGER,
    hidden INTEGER DEFAULT 0,
    is_deleted INTEGER DEFAULT 0,
    deleted_at TEXT,
    deleted_by_id INTEGER,
    deleted_reason TEXT,
    created_at TEXT,
    updated_at TEXT,
    model TEXT,
    symptom_tags TEXT,
    appearance TEXT,
    diagnostics TEXT,
    estimated_cost REAL,
    prepayment TEXT,
    master_id INTEGER
);
CREATE TABLE order_statuses (
    id INTEGER PRIMARY KEY,
    code TEXT,
    name TEXT,
    color TEXT,
    is_final INTEGER DEFAULT 0
);
CREATE TABLE order_services (
    id INTEGER PRIMARY KEY,
    order_id INTEGER,
    price REAL DEFAULT 0,
    quantity INTEGER DEFAULT 1
);
CREATE TABLE order_parts (
    id INTEGER PRIMARY KEY,
    order_id INTEGER,
    price REAL DEFAULT 0,
    quantity INTEGER DEFAULT 1
);
CREATE TABLE payments (
    id INTEGER PRIMARY KEY,
    order_id INTEGER,
    amount REAL DEFAULT 0,
    is_cancelled INTEGER DEFAULT 0
);
CREATE TABLE shop_sales (
    id INTEGER PRIMARY KEY,
    sale_date TEXT,
    created_at TEXT,
    final_amount REAL DEFAULT 0,
    paid_amount REAL DEFAULT 0,
    customer_id INTEGER,
    customer_name TEXT,
    master_id INTEGER
);
CREATE TABLE shop_sale_items (
    id INTEGER PRIMARY KEY,
    shop_sale_id INTEGER,
    item_type TEXT,
    price REAL DEFAULT 0,
    quantity INTEGER DEFAULT 1
);
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username TEXT,
    password_hash TEXT,
    role TEXT DEFAULT 'viewer',
    is_active INTEGER DEFAULT 1,
    display_name TEXT,
    is_deleted INTEGER DEFAULT 0
);
"""


def _prepare_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


def _execute(db, sql, params=()):
    conn = sqlite3.connect(db)
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def _fetchone(db, sql, params=()):
    conn = sqlite3.connect(db)
    row = conn.execute(sql, params).fetchone()
    conn.close()
    return row


def _login(client, monkeypatch, *, user_id=1, role="admin", perms=None):
    allowed = set(
        perms
        or ("view_customers", "delete_customers", "edit_customers", "view_orders")
    )
    user = {"id": user_id, "username": f"user-{user_id}", "role": role, "is_active": 1}
    monkeypatch.setattr(
        "app.middleware.auth.UserService.get_user_by_id",
        lambda uid: user if int(uid) == int(user_id) else None,
    )
    monkeypatch.setattr(
        "app.services.user_service.UserService.check_permission",
        lambda uid, perm: perm in allowed,
    )
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user_id)
        sess["_fresh"] = True
    return user


@pytest.fixture
def crm(tmp_path, monkeypatch):
    db = tmp_path / "crm-device-archive.db"
    _prepare_db(db)

    monkeypatch.setattr(Config, "DATABASE_PATH", str(db))
    monkeypatch.setattr(Config, "DATABASE_URL", "")
    monkeypatch.setenv("DATABASE_PATH", str(db))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("DB_DRIVER", "sqlite")
    monkeypatch.setenv("TRUSTED_HOSTS", "localhost,127.0.0.1")

    app = create_app(_TestConfig)
    return SimpleNamespace(app=app, client=app.test_client(), db=db)


def _seed(crm):
    """Клиенты 1 (активный) и 2 (архивный); устройства с активными/удалёнными заявками."""
    _execute(
        crm.db,
        "INSERT INTO customers (id, name, phone, email, created_at, updated_at, customer_kind, is_deleted) "
        "VALUES (1, 'Активный клиент', '79990000001', '', '2026-01-01 10:00:00', '2026-01-01 10:00:00', 'person', 0)",
    )
    _execute(
        crm.db,
        "INSERT INTO customers (id, name, phone, email, created_at, updated_at, customer_kind, is_deleted, deleted_at) "
        "VALUES (2, 'Архивный клиент', '79990000002', '', '2026-01-01 10:00:00', '2026-01-01 10:00:00', 'person', 1, '2026-02-01 10:00:00')",
    )
    _execute(crm.db, "INSERT INTO device_types (id, name) VALUES (1, 'Ноутбук')")
    _execute(crm.db, "INSERT INTO device_brands (id, name) VALUES (1, 'Apple')")

    # 10 — активное устройство (активная + удалённая заявки)
    # 11 — активное устройство только с удалённой заявкой (можно архивировать)
    # 12 — активное устройство с активной заявкой (архивировать нельзя)
    # 13 — уже архивное устройство клиента 1
    # 20 — архивное устройство клиента 2
    _execute(
        crm.db,
        "INSERT INTO devices (id, customer_id, device_type_id, device_brand_id, serial_number, created_at) "
        "VALUES (10, 1, 1, 1, 'SN-10', '2026-01-01 10:00:00')",
    )
    _execute(
        crm.db,
        "INSERT INTO devices (id, customer_id, device_type_id, device_brand_id, serial_number, created_at) "
        "VALUES (11, 1, 1, 1, 'SN-11', '2026-01-01 10:00:00')",
    )
    _execute(
        crm.db,
        "INSERT INTO devices (id, customer_id, device_type_id, device_brand_id, serial_number, created_at) "
        "VALUES (12, 1, 1, 1, 'SN-12', '2026-01-01 10:00:00')",
    )
    _execute(
        crm.db,
        "INSERT INTO devices (id, customer_id, device_type_id, device_brand_id, serial_number, created_at, "
        "is_deleted, deleted_at, deleted_by, deleted_reason) "
        "VALUES (13, 1, 1, 1, 'SN-13', '2026-01-01 10:00:00', 1, '2026-02-01 10:00:00', 1, 'Архивирование устройства')",
    )
    _execute(
        crm.db,
        "INSERT INTO devices (id, customer_id, device_type_id, device_brand_id, serial_number, created_at, "
        "is_deleted, deleted_at) "
        "VALUES (20, 2, 1, 1, 'SN-20', '2026-01-01 10:00:00', 1, '2026-02-01 10:00:00')",
    )

    _execute(
        crm.db,
        "INSERT INTO orders (id, order_id, customer_id, device_id, hidden, is_deleted, created_at) "
        "VALUES (100, 'A-100', 1, 10, 0, 0, '2026-01-02 10:00:00')",
    )
    _execute(
        crm.db,
        "INSERT INTO orders (id, order_id, customer_id, device_id, hidden, is_deleted, created_at) "
        "VALUES (101, 'A-101', 1, 10, 0, 1, '2026-01-03 10:00:00')",
    )
    _execute(
        crm.db,
        "INSERT INTO orders (id, order_id, customer_id, device_id, hidden, is_deleted, created_at) "
        "VALUES (102, 'A-102', 1, 11, 0, 1, '2026-01-04 10:00:00')",
    )
    _execute(
        crm.db,
        "INSERT INTO orders (id, order_id, customer_id, device_id, hidden, is_deleted, created_at) "
        "VALUES (103, 'A-103', 1, 12, 0, 0, '2026-01-05 10:00:00')",
    )
    _execute(
        crm.db,
        "INSERT INTO orders (id, order_id, customer_id, device_id, hidden, is_deleted, created_at) "
        "VALUES (104, 'A-104', 2, 20, 0, 1, '2026-01-06 10:00:00')",
    )


def test_device_orders_count_ignores_soft_deleted_orders(crm):
    _seed(crm)

    summaries = DeviceQueries.get_customer_devices_order_summaries([10, 11])
    assert summaries[10]["orders_count"] == 1
    assert summaries[11]["orders_count"] == 0

    result = DeviceQueries.get_devices_with_details(customer_id=1)
    by_id = {item["id"]: item for item in result["items"]}
    assert by_id[10]["orders_count"] == 1
    assert by_id[11]["orders_count"] == 0
    assert by_id[12]["orders_count"] == 1

    listed = CustomerQueries.get_customers_with_details()
    customer_one = next(item for item in listed["items"] if item["id"] == 1)
    # У клиента 4 устройства, но одно (13) в архиве — считаем только активные.
    assert customer_one["devices_count"] == 3
    assert Customer.get_by_id(1).devices_count == 3
    assert CustomerService.get_customer(1).devices_count == 3


def test_delete_device_blocked_by_active_order(crm, monkeypatch):
    _seed(crm)
    _login(crm.client, monkeypatch)

    response = crm.client.delete("/api/clients/1/devices/12")
    assert response.status_code == 400
    payload = response.get_json()
    assert payload["success"] is False
    assert payload["error"] == (
        "Нельзя удалить устройство с активными заявками. Сначала закройте или удалите заявки."
    )

    row = _fetchone(crm.db, "SELECT is_deleted FROM devices WHERE id = 12")
    assert row[0] == 0


def test_delete_device_archives_when_only_deleted_orders(crm, monkeypatch):
    _seed(crm)
    _login(crm.client, monkeypatch)

    response = crm.client.delete("/api/clients/1/devices/11")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["success"] is True
    assert payload["message"] == "Устройство перемещено в архив"

    row = _fetchone(
        crm.db,
        "SELECT is_deleted, deleted_at, deleted_by, deleted_reason FROM devices WHERE id = 11",
    )
    assert row is not None, "строка устройства должна остаться в БД"
    assert row[0] == 1
    assert row[1]
    assert row[2] == 1
    assert row[3] == "Архивирование устройства"

    # Удалённая заявка не тронута: история устройства сохраняется.
    assert _fetchone(crm.db, "SELECT COUNT(*) FROM orders WHERE device_id = 11")[0] == 1


def test_restore_device_returns_it_to_list(crm, monkeypatch):
    _seed(crm)
    _login(crm.client, monkeypatch)

    response = crm.client.post("/api/clients/1/devices/13/restore")
    assert response.status_code == 200
    assert response.get_json()["success"] is True

    row = _fetchone(
        crm.db,
        "SELECT is_deleted, deleted_at, deleted_by, deleted_reason FROM devices WHERE id = 13",
    )
    assert row == (0, None, None, None)

    active_ids = {item["id"] for item in DeviceQueries.get_devices_with_details(customer_id=1)["items"]}
    assert 13 in active_ids
    assert 13 in [device.id for device in DeviceService.get_customer_devices(1)]


def test_archived_devices_hidden_by_default(crm):
    _seed(crm)

    active_ids = {item["id"] for item in DeviceQueries.get_devices_with_details(customer_id=1)["items"]}
    assert 13 not in active_ids
    assert 10 in active_ids

    all_ids = {
        item["id"]
        for item in DeviceQueries.get_devices_with_details(
            customer_id=1, include_deleted=True
        )["items"]
    }
    assert 13 in all_ids

    assert 13 not in [device.id for device in Device.get_by_customer_id(1)]
    assert 13 in [device.id for device in Device.get_by_customer_id(1, include_deleted=True)]
    assert 13 not in [device.id for device in DeviceService.get_customer_devices(1)]
    assert 13 in [
        device.id for device in DeviceService.get_customer_devices(1, include_deleted=True)
    ]


def test_archived_customer_card_opens_with_badge(crm, monkeypatch):
    _seed(crm)
    _login(crm.client, monkeypatch)

    # По умолчанию архивный клиент не находится, но карточка обязана открываться.
    assert CustomerService.get_customer(2) is None
    assert CustomerService.get_customer(2, include_deleted=True) is not None

    response = crm.client.get("/clients/2")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Архивный клиент" in body
    assert "В архиве" in body

    # Активная карточка бейдж не показывает.
    active = crm.client.get("/clients/1")
    assert active.status_code == 200
    assert "В архиве" not in active.get_data(as_text=True)


def test_order_service_restores_archived_device_instead_of_duplicating():
    """POST /add_order ищет архивные устройства с include_deleted=True и восстанавливает их."""
    source = (ROOT / "app" / "services" / "order_service.py").read_text(encoding="utf-8")
    assert "Device.get_by_customer_id(customer_id, include_deleted=True)" in source
    assert "DeviceService.restore_device(device.id)" in source


def test_device_archive_migrations_apply_to_sqlite(tmp_path, monkeypatch):
    postgres_sql = (
        ROOT / "app/database/migrations/postgres_versions/027_device_soft_delete.sql"
    ).read_text(encoding="utf-8")
    assert "ALTER TABLE devices ADD COLUMN IF NOT EXISTS is_deleted" in postgres_sql
    assert "deleted_at" in postgres_sql
    assert "idx_devices_is_deleted" in postgres_sql

    db = tmp_path / "migration-068.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE devices (id INTEGER PRIMARY KEY, customer_id INTEGER)")
    conn.commit()
    conn.close()

    monkeypatch.setattr(Config, "DATABASE_PATH", str(db))
    monkeypatch.setattr(Config, "DATABASE_URL", "")
    monkeypatch.setenv("DATABASE_PATH", str(db))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("DB_DRIVER", "sqlite")

    migration_path = (
        ROOT / "app/database/migrations/versions/068_device_soft_delete.py"
    )
    spec = importlib.util.spec_from_file_location("migration_068_test", migration_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    module.upgrade()
    # Повторный запуск должен быть безопасным (IF NOT EXISTS / PRAGMA-проверка).
    module.upgrade()

    conn = sqlite3.connect(db)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(devices)")}
    indexes = {row[1] for row in conn.execute("PRAGMA index_list(devices)")}
    conn.close()

    assert {"is_deleted", "deleted_at", "deleted_by", "deleted_reason"} <= columns
    assert "idx_devices_is_deleted" in indexes
    # MigrationManager ищет up()/down(): алиасы должны существовать.
    assert module.up is module.upgrade
    assert module.down is module.downgrade


def test_bootstrap_dump_ships_device_archive_schema():
    dump = (
        ROOT / "database/bootstrap/nikacrm_public_sanitized.sql"
    ).read_text(encoding="utf-8")
    assert "027\tdevice_soft_delete\t" in dump
    assert "devices_idx_devices_is_deleted_pg" in dump
    readme = (ROOT / "database/bootstrap/README.md").read_text(encoding="utf-8")
    assert "001–027" in readme
