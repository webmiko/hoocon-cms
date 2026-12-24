"""Align stored H8103/H8107/H8108/H8121 specs with RU catalog 2026."""

from django.db import migrations
from django.db.models import Q

POWER_45 = "В рабочем режиме: 4,5 Вт / В режиме ожидания: 1 Вт"
POWER_5 = "В рабочем режиме: 5 Вт / В режиме ожидания: 1 Вт"
POWER_12 = "В рабочем режиме: 12 Вт / В режиме ожидания: 1 Вт"
SMALL_BODIES = ("BV265", "BV280")
LARGE_BODIES = ("BV2100", "BV2125", "BV2150")
ALL_BODIES = SMALL_BODIES + LARGE_BODIES


def _body_filter(prefix, bodies, field):
    query = Q()
    for body in bodies:
        query |= Q(**{f"{field}__startswith": f"{prefix}-{body}-"})
    return query


def _update_attr(attribute_value, prefix, bodies, slug, value):
    rows = attribute_value.objects.filter(
        _body_filter(prefix, bodies, "sku__sku_code"),
        attribute__slug=slug,
        is_manual=False,
    )
    rows.update(value=value)


def _rewrite_sku_run_time(sku_model, prefix, bodies, old, new):
    rows = sku_model.objects.filter(
        _body_filter(prefix, bodies, "sku_code"),
        copy_locked=False,
    )
    changed = []
    old_line = f"Время срабатывания: {old}."
    new_line = f"Время срабатывания: {new}." if new else ""
    for sku in rows.iterator():
        description = sku.description
        if new:
            description = description.replace(old_line, new_line)
        else:
            description = description.replace(f"{old_line}\n", "")
            if description == sku.description:
                description = description.replace(old_line, "")
        if description != sku.description:
            sku.description = description
            changed.append(sku)
    sku_model.objects.bulk_update(changed, ["description"], batch_size=200)


def _rewrite_product_copy(product, slug, old_run_time, new_run_time):
    rows = product.objects.filter(slug=slug, copy_locked=False)
    changed = []
    for row in rows.iterator():
        description = row.description.replace(
            f"– Время срабатывания: {old_run_time} (зависит от DN у части серий).",
            f"– Время срабатывания: {new_run_time}.",
        )
        description = description.replace(
            "– Степень защиты привода: IP54.",
            "– Степень защиты привода: IP44.",
        )
        if description != row.description:
            row.description = description
            changed.append(row)
    product.objects.bulk_update(changed, ["description"], batch_size=100)


def align_h81_flanged_specs(apps, schema_editor):
    AttributeValue = apps.get_model("catalog", "AttributeValue")
    Product = apps.get_model("catalog", "Product")
    SKU = apps.get_model("catalog", "SKU")

    for prefix in ("H8103", "H8121"):
        _update_attr(AttributeValue, prefix, SMALL_BODIES, "power-consumption", POWER_45)
        _update_attr(AttributeValue, prefix, LARGE_BODIES, "power-consumption", POWER_5)

    _update_attr(AttributeValue, "H8107", ALL_BODIES, "power-consumption", POWER_45)
    _update_attr(AttributeValue, "H8108", ALL_BODIES, "power-consumption", POWER_12)
    for prefix in ("H8107", "H8108"):
        _update_attr(AttributeValue, prefix, ALL_BODIES, "ip-rating", "IP44")

    _update_attr(AttributeValue, "H8107", SMALL_BODIES, "run-time", "< 100 с")
    _update_attr(AttributeValue, "H8107", LARGE_BODIES, "run-time", "< 160 с")
    _update_attr(AttributeValue, "H8108", SMALL_BODIES, "run-time", "< 20 с")
    AttributeValue.objects.filter(
        _body_filter("H8108", LARGE_BODIES, "sku__sku_code"),
        attribute__slug="run-time",
        is_manual=False,
    ).delete()

    _rewrite_sku_run_time(SKU, "H8107", SMALL_BODIES, "< 150 с", "< 100 с")
    _rewrite_sku_run_time(SKU, "H8107", LARGE_BODIES, "< 150 с", "< 160 с")
    _rewrite_sku_run_time(SKU, "H8108", LARGE_BODIES, "< 20 с", "")
    _rewrite_product_copy(
        Product,
        "h8107",
        "< 150 с",
        "< 100 с (DN65–DN80); < 160 с (DN100–DN150)",
    )
    _rewrite_product_copy(Product, "h8108", "< 20 с", "< 20 с (DN65–DN80)")


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0029_productimage_image_locked_productimage_locked_at_and_more"),
    ]

    operations = [
        migrations.RunPython(align_h81_flanged_specs, migrations.RunPython.noop),
    ]
