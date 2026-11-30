-- 026: archive customers without deleting their history.
-- "Удаление" в интерфейсе = архивирование клиента:
-- клиент скрывается из списков, но его заявки, устройства и платежи остаются.
-- Физическое удаление невозможно: на customers ссылаются orders и devices по FK.

ALTER TABLE customers ADD COLUMN IF NOT EXISTS is_deleted INTEGER DEFAULT 0;
ALTER TABLE customers ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP NULL;
ALTER TABLE customers ADD COLUMN IF NOT EXISTS deleted_by INTEGER NULL;
ALTER TABLE customers ADD COLUMN IF NOT EXISTS deleted_reason TEXT NULL;

CREATE INDEX IF NOT EXISTS idx_customers_is_deleted ON customers(is_deleted);
