CREATE VIEW IF NOT EXISTS order_item_warranty_calculation AS
WITH warranty_inputs AS (
  SELECT i.id,
         replace(substr(trim(i.purchase_at), 1, 10), '/', '-') AS purchased_on,
         p.warranty_months AS months
    FROM order_item i
    JOIN product p ON p.sku = i.sku AND p.active = 1
   WHERE p.warranty_kind = 'fixed_months'
     AND typeof(p.warranty_months) = 'integer' AND p.warranty_months > 0
),
target_months AS (
  SELECT id, purchased_on,
         date(purchased_on, 'start of month', '+' || months || ' months') AS target_month
    FROM warranty_inputs
   WHERE purchased_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
     AND substr(purchased_on, 1, 4) <> '0000'
     AND date(purchased_on, '+0 days') = purchased_on
)
SELECT id, date(target_month, '+' || (
         min(CAST(substr(purchased_on, 9, 2) AS INTEGER),
             CAST(strftime('%d', date(target_month, '+1 month', '-1 day')) AS INTEGER)) - 1
       ) || ' days') AS expires_on
  FROM target_months;

CREATE TRIGGER IF NOT EXISTS order_item_warranty_after_insert
AFTER INSERT ON order_item
BEGIN
  UPDATE order_item SET warranty_expires_on = (
    SELECT expires_on FROM order_item_warranty_calculation WHERE id = NEW.id
  ) WHERE id = NEW.id;
END;

CREATE TRIGGER IF NOT EXISTS order_item_warranty_after_purchase_update
AFTER UPDATE OF sku, purchase_at ON order_item
WHEN NEW.sku IS NOT OLD.sku OR NEW.purchase_at IS NOT OLD.purchase_at
BEGIN
  UPDATE order_item SET warranty_expires_on = (
    SELECT expires_on FROM order_item_warranty_calculation WHERE id = NEW.id
  ) WHERE id = NEW.id;
END;

CREATE TRIGGER IF NOT EXISTS order_item_warranty_after_product_insert
AFTER INSERT ON product
BEGIN
  UPDATE order_item SET warranty_expires_on = (
    SELECT expires_on FROM order_item_warranty_calculation AS c WHERE c.id = order_item.id
  ) WHERE sku = NEW.sku;
END;

CREATE TRIGGER IF NOT EXISTS order_item_warranty_after_product_update
AFTER UPDATE OF sku, active, warranty_kind, warranty_months ON product
WHEN NEW.sku IS NOT OLD.sku OR NEW.active IS NOT OLD.active
  OR NEW.warranty_kind IS NOT OLD.warranty_kind OR NEW.warranty_months IS NOT OLD.warranty_months
BEGIN
  UPDATE order_item SET warranty_expires_on = (
    SELECT expires_on FROM order_item_warranty_calculation AS c WHERE c.id = order_item.id
  ) WHERE sku IN (OLD.sku, NEW.sku);
END;

CREATE TRIGGER IF NOT EXISTS order_item_warranty_after_product_delete
AFTER DELETE ON product
BEGIN
  UPDATE order_item SET warranty_expires_on = NULL WHERE sku = OLD.sku;
END;

UPDATE order_item SET warranty_expires_on = (
  SELECT expires_on FROM order_item_warranty_calculation AS c WHERE c.id = order_item.id
)
WHERE warranty_expires_on IS NOT (
  SELECT expires_on FROM order_item_warranty_calculation AS c WHERE c.id = order_item.id
);
