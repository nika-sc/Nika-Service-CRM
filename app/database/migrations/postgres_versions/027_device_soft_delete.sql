-- 027: archive devices without deleting their history.
-- "Удаление" устройства в интерфейсе = архивирование:
-- устройство скрывается из списков и карточки клиента, но его заявки и история остаются.
-- Физическое удаление невозможно: на devices ссылаются orders по FK.

ALTER TABLE devices ADD COLUMN IF NOT EXISTS is_deleted INTEGER DEFAULT 0;
ALTER TABLE devices ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP NULL;
ALTER TABLE devices ADD COLUMN IF NOT EXISTS deleted_by INTEGER NULL;
ALTER TABLE devices ADD COLUMN IF NOT EXISTS deleted_reason TEXT NULL;

CREATE INDEX IF NOT EXISTS idx_devices_is_deleted ON devices(is_deleted);
