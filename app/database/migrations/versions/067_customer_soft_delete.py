"""067: soft-delete customers while preserving their orders/devices."""

import logging

from app.database.connection import get_db_connection

logger = logging.getLogger(__name__)


def _columns(cursor, table: str) -> set:
    cursor.execute(f"PRAGMA table_info({table})")
    return {row[1] for row in cursor.fetchall()}


def upgrade():
    with get_db_connection() as conn:
        cur = conn.cursor()
        columns = _columns(cur, "customers")
        if "is_deleted" not in columns:
            cur.execute("ALTER TABLE customers ADD COLUMN is_deleted INTEGER DEFAULT 0")
        if "deleted_at" not in columns:
            cur.execute("ALTER TABLE customers ADD COLUMN deleted_at TIMESTAMP")
        if "deleted_by" not in columns:
            cur.execute("ALTER TABLE customers ADD COLUMN deleted_by INTEGER")
        if "deleted_reason" not in columns:
            cur.execute("ALTER TABLE customers ADD COLUMN deleted_reason TEXT")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_customers_is_deleted ON customers(is_deleted)"
        )
        conn.commit()
    logger.info("067_customer_soft_delete: OK")


def downgrade():
    logger.info("067_customer_soft_delete: downgrade skipped (columns kept)")


# MigrationManager ищет функции up()/down(); сохраняем совместимость с ним.
up = upgrade
down = downgrade
