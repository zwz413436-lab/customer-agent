CREATE TABLE IF NOT EXISTS small_parcel_customs_items (
    code TEXT PRIMARY KEY,
    name_en TEXT NOT NULL UNIQUE,
    name_zh TEXT NOT NULL UNIQUE,
    unit_price_usd_cents INTEGER NOT NULL CHECK (unit_price_usd_cents > 0),
    declared_quantity INTEGER NOT NULL DEFAULT 1 CHECK (declared_quantity > 0),
    default_destination_unit_price_usd_cents INTEGER GENERATED ALWAYS AS (
        unit_price_usd_cents
    ) VIRTUAL,
    has_battery INTEGER NOT NULL CHECK (has_battery IN (0, 1)),
    sort_order INTEGER NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS small_parcel_product_aliases (
    product_name TEXT PRIMARY KEY,
    customs_code TEXT NOT NULL REFERENCES small_parcel_customs_items(code)
) STRICT;

INSERT INTO small_parcel_customs_items
    (code, name_en, name_zh, unit_price_usd_cents, has_battery, sort_order)
VALUES
    ('decorative_lights', 'Decorative lights', '装饰灯', 200, 0, 1),
    ('usb_cable', 'USB cable', 'USB数据线', 101, 0, 2),
    ('adapter', 'adapter', '适配器', 101, 0, 3),
    ('screw', 'screw', '螺丝', 101, 0, 4),
    ('lamp_cover', 'Lamp cover', '灯盖', 200, 0, 5),
    ('remote_control', 'remote control', '遥控器', 101, 1, 6)
ON CONFLICT(code) DO NOTHING;

UPDATE small_parcel_customs_items
SET unit_price_usd_cents = 101
WHERE unit_price_usd_cents = 100;

INSERT INTO small_parcel_product_aliases (product_name, customs_code)
VALUES
    ('灯具', 'decorative_lights'),
    ('盟贺电源光感器', 'usb_cable'),
    ('延长线', 'usb_cable'),
    ('盟贺电源配件包', 'adapter'),
    ('安装支架', 'adapter'),
    ('盟贺60W配件包', 'adapter'),
    ('盟贺配件包', 'adapter'),
    ('盟贺安装支架', 'adapter'),
    ('插针', 'screw'),
    ('伞盖', 'lamp_cover')
ON CONFLICT(product_name) DO NOTHING;
