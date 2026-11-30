"""Архивирование клиентов: счётчики, удаление, восстановление и архив заявок."""

import importlib.util
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import create_app
from app.config import Config
from app.database.queries.customer_queries import CustomerQueries
from app.models.customer import Customer
from app.services.customer_service import CustomerService

ROOT = Path(__file__).resolve().parents[1]


class _TestConfig(Config):
    TESTING = True
    TRUSTED_HOSTS = ["localhost", "127.0.0.1"]
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False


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
    legal_name TEXT,
    is_deleted INTEGER DEFAULT 0,
    deleted_at TEXT,
    deleted_by INTEGER,
    deleted_reason TEXT,
    portal_enabled INTEGER DEFAULT 0,
    portal_password_changed INTEGER DEFAULT 0
);
CREATE TABLE devices (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER,
    is_deleted INTEGER DEFAULT 0
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    order_id TEXT,
    customer_id INTEGER,
    device_id INTEGER,
    hidden INTEGER DEFAULT 0,
    is_deleted INTEGER DEFAULT 0,
    deleted_at TEXT,
    deleted_by_id INTEGER,
    deleted_reason TEXT,
    created_at TEXT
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
    allowed = set(perms or ("view_customers", "delete_customers", "edit_customers", "view_orders"))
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
    db = tmp_path / "crm-archive.db"
    _prepare_db(db)

    monkeypatch.setattr(Config, "DATABASE_PATH", str(db))
    monkeypatch.setattr(Config, "DATABASE_URL", "")
    monkeypatch.setenv("DATABASE_PATH", str(db))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("DB_DRIVER", "sqlite")
    monkeypatch.setenv("TRUSTED_HOSTS", "localhost,127.0.0.1")

    app = create_app(_TestConfig)
    return SimpleNamespace(app=app, client=app.test_client(), db=db)


def _seed_customers(db):
    """Клиент 1 — активная + удалённая заявки, клиент 2 — только удалённая."""
    _execute(
        db,
        "INSERT INTO customers (id, name, phone, email, created_at, updated_at, customer_kind, is_deleted) "
        "VALUES (1, 'Активный клиент', '79990000001', '', '2026-01-01 10:00:00', '2026-01-01 10:00:00', 'person', 0)",
    )
    _execute(
        db,
        "INSERT INTO customers (id, name, phone, email, created_at, updated_at, customer_kind, is_deleted) "
        "VALUES (2, 'Клиент без активных заявок', '79990000002', '', '2026-01-01 10:00:00', '2026-01-01 10:00:00', 'person', 0)",
    )
    _execute(
        db,
        "INSERT INTO orders (id, order_id, customer_id, hidden, is_deleted, created_at) "
        "VALUES (101, 'A-101', 1, 0, 0, '2026-01-02 10:00:00')",
    )
    _execute(
        db,
        "INSERT INTO orders (id, order_id, customer_id, hidden, is_deleted, created_at) "
        "VALUES (102, 'A-102', 1, 0, 1, '2026-01-03 10:00:00')",
    )
    _execute(
        db,
        "INSERT INTO orders (id, order_id, customer_id, hidden, is_deleted, created_at) "
        "VALUES (103, 'A-103', 2, 0, 1, '2026-01-04 10:00:00')",
    )


def test_orders_count_ignores_soft_deleted_orders(crm):
    _seed_customers(crm.db)

    result = CustomerQueries.get_customers_with_details()
    by_id = {item["id"]: item for item in result["items"]}

    assert by_id[1]["orders_count"] == 1
    assert by_id[2]["orders_count"] == 0

    assert Customer.get_by_id(2).orders_count == 0
    assert CustomerService.get_customer(2).orders_count == 0


def test_archived_clients_visible_only_with_flag(crm, monkeypatch):
    _seed_customers(crm.db)
    _execute(
        crm.db,
        "UPDATE customers SET is_deleted = 1, deleted_at = '2026-02-01 10:00:00' WHERE id = 2",
    )
    _login(crm.client, monkeypatch)

    default = crm.client.get("/api/datatables/clients?draw=1&start=0&length=25").get_json()
    assert default["recordsTotal"] == 1
    assert all("Клиент без активных заявок" not in row["client"] for row in default["data"])

    archived = crm.client.get(
        "/api/datatables/clients?draw=1&start=0&length=25&archived=1"
    ).get_json()
    assert archived["recordsTotal"] == 2
    row = next(
        row for row in archived["data"] if "Клиент без активных заявок" in row["client"]
    )
    assert "В архиве" in row["client"]
    assert "restoreCustomer(2)" in row["actions"]


def test_delete_archives_customer_with_deleted_orders(crm, monkeypatch):
    _seed_customers(crm.db)
    _execute(crm.db, "INSERT INTO devices (id, customer_id) VALUES (501, 2)")
    _login(crm.client, monkeypatch)

    response = crm.client.delete("/api/customers/2")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["success"] is True
    assert payload["message"] == "Клиент перемещён в архив"

    row = _fetchone(
        crm.db,
        "SELECT is_deleted, deleted_at, deleted_by, deleted_reason FROM customers WHERE id = 2",
    )
    assert row is not None, "строка клиента должна остаться в БД"
    assert row[0] == 1
    assert row[1]
    assert row[2] == 1
    assert row[3] == "Архивирование клиента"

    # Устройство и удалённая заявка не тронуты.
    assert _fetchone(crm.db, "SELECT COUNT(*) FROM devices WHERE customer_id = 2")[0] == 1
    assert _fetchone(crm.db, "SELECT COUNT(*) FROM orders WHERE customer_id = 2")[0] == 1

    active_ids = {item["id"] for item in CustomerQueries.get_customers_with_details()["items"]}
    all_ids = {
        item["id"]
        for item in CustomerQueries.get_customers_with_details(include_deleted=True)["items"]
    }
    assert 2 not in active_ids
    assert 2 in all_ids


def test_delete_blocked_by_active_order(crm, monkeypatch):
    _seed_customers(crm.db)
    _login(crm.client, monkeypatch)

    response = crm.client.delete("/api/customers/1")
    assert response.status_code == 400
    payload = response.get_json()
    assert payload["success"] is False
    assert payload["error"] == (
        "Нельзя удалить клиента с активными заявками. Сначала закройте или удалите заявки."
    )

    row = _fetchone(crm.db, "SELECT is_deleted FROM customers WHERE id = 1")
    assert row[0] == 0


def test_restore_returns_customer_to_list(crm, monkeypatch):
    _seed_customers(crm.db)
    _execute(
        crm.db,
        "UPDATE customers SET is_deleted = 1, deleted_at = '2026-02-01 10:00:00', "
        "deleted_by = 1, deleted_reason = 'Архивирование клиента' WHERE id = 2",
    )
    _login(crm.client, monkeypatch)

    response = crm.client.post("/api/customers/2/restore")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["success"] is True

    row = _fetchone(
        crm.db,
        "SELECT is_deleted, deleted_at, deleted_by, deleted_reason FROM customers WHERE id = 2",
    )
    assert row == (0, None, None, None)

    active_ids = {item["id"] for item in CustomerQueries.get_customers_with_details()["items"]}
    assert 2 in active_ids
    assert CustomerService.get_customer(2) is not None


def test_orders_archive_is_admin_only(crm, monkeypatch):
    _execute(
        crm.db,
        "INSERT INTO customers (id, name, phone) VALUES (7, 'Клиент архива', '79990000007')",
    )
    _execute(
        crm.db,
        "INSERT INTO orders (id, order_id, customer_id, hidden, is_deleted, deleted_at, "
        "deleted_by_id, deleted_reason) VALUES "
        "(201, 'A-201', 7, 0, 1, '2026-02-02 12:00:00', 1, 'Дубликат')",
    )
    _execute(
        crm.db,
        "INSERT INTO users (id, username, password_hash, role, display_name) "
        "VALUES (1, 'admin', 'x', 'admin', 'Администратор')",
    )

    captured = {}

    def fake_render(template_name, **context):
        captured["template"] = template_name
        captured["orders"] = context.get("orders")
        return "archive-page"

    monkeypatch.setattr("app.routes.orders.render_template", fake_render)
    _login(crm.client, monkeypatch, user_id=1, role="admin")

    response = crm.client.get("/orders/archive")
    assert response.status_code == 200
    assert response.get_data(as_text=True) == "archive-page"
    assert captured["template"] == "orders_archive.html"
    assert len(captured["orders"]) == 1
    archived = captured["orders"][0]
    assert archived["order_id"] == "A-201"
    assert archived["customer_name"] == "Клиент архива"
    assert archived["deleted_by_name"] == "Администратор"
    assert archived["deleted_reason"] == "Дубликат"

    # Менеджер с view_orders архив не видит.
    manager_client = crm.app.test_client()
    _login(
        manager_client,
        monkeypatch,
        user_id=2,
        role="manager",
        perms=("view_orders",),
    )
    forbidden = manager_client.get("/orders/archive")
    assert forbidden.status_code == 403


def test_archive_ui_and_routes_are_wired():
    clients = (ROOT / "templates/clients.html").read_text(encoding="utf-8")
    assert "Показать архивных" in clients
    assert "restoreCustomer" in clients

    orders_list = (ROOT / "templates/all_orders.html").read_text(encoding="utf-8")
    assert "orders.orders_archive" in orders_list
    assert "current_user.role == 'admin'" in orders_list

    archive_template = (ROOT / "templates/orders_archive.html").read_text(encoding="utf-8")
    assert "Архив заявок" in archive_template
    assert "deleted_by_name" in archive_template
    assert "deleted_reason" in archive_template

    orders_routes = (ROOT / "app/routes/orders.py").read_text(encoding="utf-8")
    assert "@bp.route('/orders/archive')" in orders_routes
    assert "abort(403)" in orders_routes


def test_customer_archive_migrations_apply_to_sqlite(tmp_path, monkeypatch):
    postgres_sql = (
        ROOT / "app/database/migrations/postgres_versions/026_customer_soft_delete.sql"
    ).read_text(encoding="utf-8")
    assert "ALTER TABLE customers ADD COLUMN IF NOT EXISTS is_deleted" in postgres_sql
    assert "deleted_at" in postgres_sql
    assert "idx_customers_is_deleted" in postgres_sql

    db = tmp_path / "migration-067.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT)")
    conn.commit()
    conn.close()

    monkeypatch.setattr(Config, "DATABASE_PATH", str(db))
    monkeypatch.setattr(Config, "DATABASE_URL", "")
    monkeypatch.setenv("DATABASE_PATH", str(db))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("DB_DRIVER", "sqlite")

    migration_path = (
        ROOT / "app/database/migrations/versions/067_customer_soft_delete.py"
    )
    spec = importlib.util.spec_from_file_location("migration_067_test", migration_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    module.upgrade()

    conn = sqlite3.connect(db)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(customers)")}
    indexes = {row[1] for row in conn.execute("PRAGMA index_list(customers)")}
    conn.close()

    assert {"is_deleted", "deleted_at", "deleted_by", "deleted_reason"} <= columns
    assert "idx_customers_is_deleted" in indexes
    # MigrationManager ищет up()/down(): алиасы должны существовать.
    assert module.up is module.upgrade
    assert module.down is module.downgrade

def test_archived_customer_found_for_order_creation(crm):
    """Архивный клиент не должен превращаться в дубль при новой заявке."""
    _seed_customers(crm.db)
    _execute(
        crm.db,
        "UPDATE customers SET is_deleted = 1, deleted_at = '2026-02-01 10:00:00' WHERE id = 2",
    )

    assert Customer.get_by_phone("79990000002") is None
    archived = Customer.get_by_phone("79990000002", include_deleted=True)
    assert archived is not None
    assert archived.is_deleted == 1

    assert CustomerService.restore_customer(2) is True
    restored = Customer.get_by_phone("79990000002")
    assert restored is not None
    assert restored.is_deleted == 0
    assert _fetchone(crm.db, "SELECT is_deleted FROM customers WHERE id = 2")[0] == 0


def test_create_order_looks_up_archived_customers():
    """POST /add_order обязан искать клиента с include_deleted=True."""
    source = (ROOT / "app" / "services" / "order_service.py").read_text(encoding="utf-8")
    assert "Customer.get_by_phone(phone, include_deleted=True)" in source
